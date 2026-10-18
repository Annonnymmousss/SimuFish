"""Structured output: the three gates, the repair loop, and the first-pass metric."""

from __future__ import annotations

import json
from typing import Any, Literal
from uuid import uuid4

import pytest
from app.agents.prompts import PromptRegistry, RenderedPrompt
from app.agents.structured import (
    StructuredOutputError,
    extract_json,
    ids_exist,
    in_choices,
    output_contract,
    run_structured,
)
from app.domain.cost import CostRollup
from app.llm.budget import call_context
from langchain_core.messages import AIMessage
from pydantic import BaseModel, Field

from tests.unit.test_llm_router import ScriptedModel, build_metered_router


class Decision(BaseModel):
    """A tight output model: enums and bounds, not free text (see 2.1's Output rule)."""

    action: Literal["buy", "churn", "wait"]
    confidence: int = Field(ge=1, le=10)
    cites: list[str] = Field(default_factory=list)
    rationale: str = Field(min_length=3, max_length=200)


PROMPT = RenderedPrompt(name="t.decide", version="t.decide@abc123", text="Decide.")


def reply(**fields: Any) -> AIMessage:
    payload = {"action": "buy", "confidence": 7, "cites": [], "rationale": "price fell"}
    payload.update(fields)
    return AIMessage(content=json.dumps(payload))


def wait() -> Decision:
    return Decision(action="wait", confidence=1, cites=[], rationale="degraded fallback")


def runner(script: list[Any]) -> tuple[Any, dict[str, ScriptedModel], Any]:
    return build_metered_router({"openai/gpt-oss-20b": script})


# ------------------------------------------------------------------ json extraction


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"a": 1}', '{"a": 1}'),
        ('```json\n{"a": 1}\n```', '{"a": 1}'),
        ('Sure!\n{"a": 1}\nHope that helps.', '{"a": 1}'),
        ('{"nested": {"b": 2}}', '{"nested": {"b": 2}}'),
        ('{"text": "a } { b"}', '{"text": "a } { b"}'),
    ],
    ids=["bare", "fenced", "prose-wrapped", "nested", "braces-in-string"],
)
def test_json_is_recovered_from_whatever_the_model_wrapped_it_in(raw: str, expected: str) -> None:
    """Refusing fenced or chatty replies would waste a repair round on a correct answer."""
    assert extract_json(raw) == expected


# ------------------------------------------------------------------ gate 1: schema


async def test_a_valid_reply_passes_on_the_first_attempt() -> None:
    router, models, _ = runner([reply()])
    result = await run_structured(router, task="persona_turn", prompt=PROMPT, output=Decision)

    assert result.value.action == "buy"
    assert (result.source, result.attempts, result.first_pass) == ("model", 1, True)
    assert result.violations == ()
    assert models["openai/gpt-oss-20b"].calls == 1


async def test_malformed_json_is_repaired_with_the_error_in_the_prompt() -> None:
    router, models, _ = runner([AIMessage(content="I think they should buy."), reply()])
    result = await run_structured(router, task="persona_turn", prompt=PROMPT, output=Decision)

    assert result.value.action == "buy"
    assert (result.source, result.attempts, result.first_pass) == ("repair", 2, False)
    assert "Invalid JSON" in result.violations[0], result.violations
    # The repair turn shows the model its own output plus the errors.
    sent = models["openai/gpt-oss-20b"].last_messages
    assert [m.type for m in sent] == ["system", "human", "ai", "human"]
    assert "could not be used" in sent[-1].content


async def test_a_schema_violation_names_the_offending_field() -> None:
    router, _, _ = runner([reply(confidence=99), reply()])
    result = await run_structured(router, task="persona_turn", prompt=PROMPT, output=Decision)

    assert result.attempts == 2
    assert "confidence" in result.violations[0]


async def test_an_unknown_enum_value_is_rejected_not_coerced() -> None:
    router, _, _ = runner([reply(action="panic"), reply()])
    result = await run_structured(router, task="persona_turn", prompt=PROMPT, output=Decision)
    assert result.value.action == "buy"
    assert "action" in result.violations[0]


# ---------------------------------------------------------------- gate 2: semantic


async def test_an_action_outside_the_allowed_set_goes_through_repair() -> None:
    """Legality changes per turn, so it cannot live in the schema."""
    router, _, _ = runner([reply(action="buy"), reply(action="wait")])
    result = await run_structured(
        router,
        task="persona_turn",
        prompt=PROMPT,
        output=Decision,
        checks=[in_choices("action", ["wait", "churn"])],
    )

    assert result.value.action == "wait"
    assert result.attempts == 2
    assert "not allowed here" in result.violations[0]


async def test_fabricated_ids_are_caught() -> None:
    router, _, _ = runner([reply(cites=["m_1", "m_999"]), reply(cites=["m_1"])])
    result = await run_structured(
        router,
        task="persona_turn",
        prompt=PROMPT,
        output=Decision,
        checks=[ids_exist("cites", ["m_1", "m_2"])],
    )

    assert result.value.cites == ["m_1"]
    assert "m_999" in result.violations[0]


async def test_all_semantic_violations_are_reported_together() -> None:
    router, _, _ = runner([reply(action="buy", cites=["m_9"]), reply(action="wait")])
    result = await run_structured(
        router,
        task="persona_turn",
        prompt=PROMPT,
        output=Decision,
        checks=[in_choices("action", ["wait"]), ids_exist("cites", ["m_1"])],
    )
    assert len(result.violations) == 2


# ---------------------------------------------------------------- gate 3: fallback


async def test_exhausted_repairs_fall_back_instead_of_halting_the_run() -> None:
    router, models, _ = runner([AIMessage(content="nope")])
    result = await run_structured(
        router, task="persona_turn", prompt=PROMPT, output=Decision, fallback=wait, max_repairs=2
    )

    assert (result.source, result.attempts) == ("fallback", 3)
    assert result.value.action == "wait"
    assert result.response is None
    assert models["openai/gpt-oss-20b"].calls == 3, "one initial attempt plus two repairs"


async def test_without_a_fallback_exhaustion_raises() -> None:
    router, _, _ = runner([AIMessage(content="nope")])
    with pytest.raises(StructuredOutputError, match="could not be produced in 3 attempts"):
        await run_structured(
            router, task="persona_turn", prompt=PROMPT, output=Decision, max_repairs=2
        )


async def test_repair_budget_is_configurable() -> None:
    router, models, _ = runner([AIMessage(content="nope")])
    await run_structured(
        router, task="persona_turn", prompt=PROMPT, output=Decision, fallback=wait, max_repairs=0
    )
    assert models["openai/gpt-oss-20b"].calls == 1, "no repairs means exactly one attempt"


# ------------------------------------------------------------------- the metric


async def test_first_pass_rate_is_derivable_from_the_ledger() -> None:
    run = uuid4()
    router, _, ledger = runner([reply(), AIMessage(content="nope"), reply(), reply()])
    # Distinct prompts on purpose: two identical calls would (correctly) replay
    # from the cache, and a replayed first attempt always passes.
    second = RenderedPrompt(name="t.decide", version=PROMPT.version, text="Decide again.")

    with call_context(run_id=run):
        await run_structured(router, task="persona_turn", prompt=PROMPT, output=Decision)
        await run_structured(router, task="persona_turn", prompt=second, output=Decision)

    rollup = CostRollup.of(await ledger.entries_for_run(run))
    assert rollup.structured_calls == 2
    assert rollup.structured_repaired == 1
    assert rollup.structured_first_pass_rate == 0.5


async def test_plain_calls_are_not_counted_as_structured() -> None:
    run = uuid4()
    router, _, ledger = runner([reply(), reply()])

    with call_context(run_id=run):
        await router.complete("persona_turn", _plain_request())
        await run_structured(router, task="persona_turn", prompt=PROMPT, output=Decision)

    rollup = CostRollup.of(await ledger.entries_for_run(run))
    assert rollup.calls == 2
    assert rollup.structured_calls == 1
    assert rollup.structured_first_pass_rate == 1.0


async def test_the_metric_is_zero_when_nothing_structured_ran() -> None:
    assert CostRollup.of([]).structured_first_pass_rate == 0.0


def _plain_request() -> Any:
    from app.llm.base import ChatMessage, ChatRequest

    return ChatRequest(messages=(ChatMessage(role="user", content="hi"),))


# ------------------------------------------------------------------ the templates


def test_the_system_templates_are_registered_and_exempt_from_the_contract() -> None:
    registry = PromptRegistry()
    assert {"system.json_only", "system.repair"} <= set(registry.names())
    registry.validate_all()  # utilities: instructions, with no agent behind them


def test_the_model_is_shown_an_example_shape_not_a_schema() -> None:
    """The fix for a 0.73 first-pass rate: a schema dump invited schema-shaped replies.

    Recorded fixtures showed answers like `{"properties": {...}, "required": [...]}`
    — and worse, the dump leaked the class docstring as `description`, which is
    written for developers. An instance-shaped contract is unambiguous and cheaper.
    """
    contract = output_contract(Decision)

    assert '"action": "buy" | "churn" | "wait"' in contract
    assert '"confidence": integer (1..10)' in contract
    assert '"rationale": string (3..200 chars)' in contract
    assert "properties" not in contract and "required" not in contract
    assert "tight output model" not in contract.lower(), "the docstring must not leak"


def test_the_instruction_prompt_carries_the_contract() -> None:
    rendered = PromptRegistry().render("system.json_only", contract=output_contract(Decision))
    assert '"action"' in rendered.text
    assert "do not reply with the shape itself" in rendered.text.lower()
    assert rendered.version.startswith("system.json_only@")


def test_optional_and_list_fields_render_readably() -> None:
    class Nested(BaseModel):
        """Docstring that must not reach the model."""

        cites: list[str] = Field(default_factory=list)
        note: str | None = None

    contract = output_contract(Nested)
    assert '"cites": [string, ...] (optional)' in contract
    assert "must not reach the model" not in contract
