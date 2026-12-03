"""Structured output with validation gates.

A model that returns prose where a schema was asked for cannot be allowed to halt
a 20-round simulation. Every structured call therefore passes three gates:

  1. **Schema** — parse the reply into a Pydantic model. On failure the model is
     shown its own output and the exact validation errors, and asked to fix them
     (bounded repairs). This is where most failures are recoverable.
  2. **Semantic** — checks the schema cannot express: does that memory id exist,
     is that action in this agent's action set, does the target entity exist.
     These also go through the repair loop, because they are fixable by the model.
  3. **Degraded fallback** — if the gates still fail, return a caller-supplied
     safe value (`wait`, `no_action`, importance 5) rather than raising. The run
     continues with one dull turn instead of dying.

The caller decides how strict to be: with no fallback, exhaustion raises
`StructuredOutputError`.

Output models should be as tight as the domain allows — enums over free text,
`Field(ge=..., le=...)` over "a number" — because every constraint the schema
expresses is one the repair loop can state precisely:

    class Importance(BaseModel):
        score: int = Field(ge=1, le=10)
        confidence: Literal["low", "medium", "high"]
        reason: str = Field(min_length=3, max_length=200)
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

from app.agents.prompts import PromptRegistry, RenderedPrompt
from app.core.logging import get_logger
from app.llm.base import ChatMessage, ChatRequest, ChatResponse
from app.llm.budget import call_context
from app.llm.errors import LLMError
from app.llm.registry import Task

_log = get_logger("app.agents.structured")


class StructuredCaller(Protocol):
    """Whatever runs the call: a bare `ModelRouter`, or an `LLMPipeline` with
    middleware in front of it. The runner only needs `complete`."""

    async def complete(
        self, task: Task, request: ChatRequest, *, priority: int | None = None
    ) -> ChatResponse: ...


#: A check the schema cannot express. Returns violation messages; empty means pass.
type SemanticCheck[T] = Callable[[T], Sequence[str]]
Source = Literal["model", "repair", "fallback"]


class StructuredOutputError(LLMError):
    """Every gate failed and the caller supplied no fallback."""

    code = "structured_output_failed"
    message = "The model could not produce valid output."


@dataclass(frozen=True, slots=True)
class StructuredResult[T]:
    value: T
    #: "model" = first attempt, "repair" = a later attempt, "fallback" = degraded.
    source: Source
    attempts: int
    #: Everything the gates complained about on the way, in order.
    violations: tuple[str, ...]
    #: None when the value came from the fallback.
    response: ChatResponse | None

    @property
    def first_pass(self) -> bool:
        return self.source == "model"


def output_contract(model: type[BaseModel]) -> str:
    """A compact, instance-shaped description of the required object.

    Deliberately *not* `model_json_schema()`. Dumping a schema invites the model
    to answer with a schema — recorded fixtures showed replies like
    `{"properties": {...}, "required": [...]}` — and it leaks the class docstring
    as `description`, which is written for developers, not for a model. An example
    shape is both unambiguous and cheaper in tokens.
    """
    schema = model.model_json_schema()
    definitions = schema.get("$defs", {})
    lines = []
    for name, spec in schema.get("properties", {}).items():
        spec = _resolve(spec, definitions)
        hint = _type_hint(spec, definitions)
        comment = f"  // {spec['description']}" if spec.get("description") else ""
        optional = "" if name in schema.get("required", []) else " (optional)"
        lines.append(f'  "{name}": {hint}{optional},{comment}')
    body = "\n".join(lines).rstrip(",")
    return "{\n" + body + "\n}"


def _resolve(spec: dict[str, Any], definitions: dict[str, Any]) -> dict[str, Any]:
    if "$ref" in spec:
        return {**definitions.get(spec["$ref"].rsplit("/", 1)[-1], {}), **spec}
    if "allOf" in spec and len(spec["allOf"]) == 1:
        return {**_resolve(spec["allOf"][0], definitions), **spec}
    return spec


def _type_hint(spec: dict[str, Any], definitions: dict[str, Any]) -> str:
    """How one field should look, with its constraints stated inline."""
    if enum := spec.get("enum"):
        return " | ".join(json.dumps(option) for option in enum)
    kind = spec.get("type")
    if kind == "integer" or kind == "number":
        low, high = spec.get("minimum"), spec.get("maximum")
        bounds = f" ({low}..{high})" if low is not None and high is not None else ""
        return f"{kind}{bounds}"
    if kind == "string":
        low, high = spec.get("minLength"), spec.get("maxLength")
        bounds = f" ({low}..{high} chars)" if high else ""
        return f"string{bounds}"
    if kind == "array":
        inner = _resolve(spec.get("items", {}), definitions)
        return f"[{_type_hint(inner, definitions)}, ...]"
    if kind == "object":
        return "object"
    if kind == "boolean":
        return "true | false"
    return "value"


def extract_json(text: str) -> str:
    """Pull the JSON object out of a reply that may be wrapped in prose or fences.

    Models add ```json fences and leading apologies even when told not to; refusing
    to parse those would waste a repair round on a reply that is actually correct.
    """
    cleaned = text.strip()
    if "```" in cleaned:
        blocks = cleaned.split("```")
        # Odd indices are fenced bodies; drop a leading language tag.
        for block in blocks[1::2]:
            body = block.split("\n", 1)[-1] if block[:20].strip().isalpha() else block
            if (candidate := _first_object(body)) is not None:
                return candidate
    return _first_object(cleaned) or cleaned


def _first_object(text: str) -> str | None:
    """The first balanced {...}, ignoring braces inside strings."""
    start = text.find("{")
    if start == -1:
        return None
    depth, in_string, escaped = 0, False, False
    for index in range(start, len(text)):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            in_string = not in_string
        elif not in_string:
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return text[start : index + 1]
    return None


def in_choices[T: BaseModel](field: str, allowed: Sequence[str]) -> SemanticCheck[T]:
    """Gate 2: the value must be one the caller actually permits right now.

    Distinct from an enum: an agent's legal action set changes per turn (it cannot
    `invest` with no cash), so this cannot live in the schema.
    """

    def check(value: T) -> Sequence[str]:
        actual = getattr(value, field, None)
        if actual in allowed:
            return ()
        return [f"{field}={actual!r} is not allowed here; choose one of: {', '.join(allowed)}"]

    return check


def ids_exist[T: BaseModel](field: str, known: Sequence[str]) -> SemanticCheck[T]:
    """Gate 2: every referenced id must exist — the anti-fabrication check."""

    def check(value: T) -> Sequence[str]:
        referenced = getattr(value, field, None) or []
        unknown = [str(item) for item in referenced if str(item) not in known]
        if not unknown:
            return ()
        return [f"{field} refers to ids that do not exist: {', '.join(unknown)}"]

    return check


async def run_structured[T: BaseModel](
    caller: StructuredCaller,
    *,
    task: Task,
    prompt: RenderedPrompt,
    output: type[T],
    checks: Sequence[SemanticCheck[T]] = (),
    fallback: Callable[[], T] | None = None,
    max_repairs: int = 2,
    temperature: float = 0.2,
    seed: int | None = None,
    max_output_tokens: int | None = None,
    prompts: PromptRegistry | None = None,
    system_prompt: str = "system.json_only",
    repair_prompt: str = "system.repair",
    contract: str | None = None,
    on_rejection: Callable[[str, Sequence[str], int], None] | None = None,
    excluded_families: tuple[str, ...] = (),
) -> StructuredResult[T]:
    """Ask for `output`, repairing up to `max_repairs` times, then degrade or raise.

    `seed` is for callers whose task has one right answer. Reading facts out of a
    fixed text is such a task: two runs over the same scenario should produce the
    same world, and an extractor that samples is one whose output nobody can
    measure — the first extraction eval moved its own relation F1 by 0.12 between
    two recordings of an unchanged suite. Every model in the registry accepts a
    seed; `Sampling.for_spec` drops it for any that stops.
    """
    prompts = prompts or PromptRegistry()
    contract = contract if contract is not None else output_contract(output)
    instruction = prompts.render(system_prompt, contract=contract)

    history: list[ChatMessage] = [
        ChatMessage(role="system", content=instruction.text),
        ChatMessage(role="user", content=prompt.text),
    ]
    violations: list[str] = []

    for attempt in range(1, max_repairs + 2):
        request = ChatRequest(
            messages=tuple(history),
            temperature=temperature,
            seed=seed,
            max_output_tokens=max_output_tokens,
            # The semantic prompt is the one worth attributing spend to; the
            # repair template is fixed infrastructure.
            prompt_version=prompt.version,
            excluded_families=excluded_families,
        )
        # Tagging the attempt is what makes first-pass rate computable from the ledger.
        with call_context(structured_attempt=attempt):
            response = await caller.complete(task, request)

        problems = _validate(response.text, output, checks)
        if not isinstance(problems, list):
            return StructuredResult(
                value=problems,
                source="model" if attempt == 1 else "repair",
                attempts=attempt,
                violations=tuple(violations),
                response=response,
            )

        if on_rejection is not None:
            on_rejection(response.text, problems, attempt)
        violations.extend(problems)
        _log.info(
            "agent.structured_rejected",
            task=task,
            attempt=attempt,
            prompt_version=prompt.version,
            violations=problems,
        )
        if attempt > max_repairs:
            break
        repair = prompts.render(
            repair_prompt, contract=contract, errors="\n".join(f"- {p}" for p in problems)
        )
        history += [
            ChatMessage(role="assistant", content=response.text),
            ChatMessage(role="user", content=repair.text),
        ]

    attempts = max_repairs + 1
    if fallback is None:
        raise StructuredOutputError(
            f"{output.__name__} could not be produced in {attempts} attempts: "
            + "; ".join(violations[-3:]),
            model=None,
        )
    _log.warning(
        "agent.structured_fallback", task=task, attempts=attempts, violations=violations[-3:]
    )
    return StructuredResult(
        value=fallback(),
        source="fallback",
        attempts=attempts,
        violations=tuple(violations),
        response=None,
    )


def _validate[T: BaseModel](
    text: str, output: type[T], checks: Sequence[SemanticCheck[T]]
) -> T | list[str]:
    """Gates 1 and 2. Returns the parsed value, or the problems to repair."""
    try:
        # `model_validate_json` reports malformed JSON and schema violations the
        # same way — as a ValidationError — so one branch covers gate 1 entirely.
        value = output.model_validate_json(extract_json(text))
    except ValidationError as error:
        return [
            f"{'.'.join(str(part) for part in item['loc']) or 'body'}: {item['msg']}"
            for item in error.errors(include_url=False, include_input=False)
        ]

    if problems := [message for check in checks for message in check(value)]:
        return problems
    return value
