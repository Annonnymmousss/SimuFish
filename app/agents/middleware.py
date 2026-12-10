"""Middleware around a model call.

The router owns the transport — rate limits, retries, breakers, cache, ledger,
spans — so middleware here is about *shaping the request before it leaves the
process*, which is exactly the part the router must not guess at:

  * `scrub_secrets` — a prompt that leaks an API key leaks it into the response
    cache and the trace backend as well, where it lives indefinitely. This runs
    first, so nothing downstream ever sees the original.
  * `trim_to_context` — the registry declares each model's context window;
    something has to make requests fit it. Drops oldest turns, keeping system
    messages.
  * `guard_request` — refuses what still does not fit, with our own error rather
    than a provider 400 fifteen seconds later.
  * `record_shaping` — reports what the middleware did on the response and the
    current span, so a surprising answer can be traced to a trimmed prompt.

Order is semantic for the request-shaping three: `scrub` first, so nothing
downstream (including the cache and the trace backend) sees the original; then
`trim` before `guard`, because reversing those two rejects the very request
trimming would have fixed. `tests/unit/test_middleware.py` asserts that.

`record_shaping` is the exception: it works on the way *out*, reading notes the
others left on the way in, so its position in the list does not change what it
reports. That is tested too, so nobody "fixes" the order later.

This is **not** LangChain's `create_agent` middleware, and does not replace it.
The two sit at different levels and will coexist:

* this chain wraps **one model call** — what leaves the process, and what the
  cache and the trace backend therefore keep;
* LangChain middleware (Phase 3) wraps the **agent loop** — whether to call a
  tool or answer, when to summarise state, when to stop.

The application publishes an `LLMPipeline` and never a bare `ModelRouter`
(`app.state.llm`, `LLMDep`), so the default path is the protected one. Reaching
`pipeline.router` is for the ledger, budget and breakers; calling through it
would skip everything above.
"""

from __future__ import annotations

import random
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace

from opentelemetry.trace import get_current_span

from app.core.logging import get_logger
from app.core.redaction import SECRET_PATTERNS as SECRET_PATTERNS
from app.core.redaction import redact as _redact
from app.llm.base import ChatMessage, ChatRequest, ChatResponse, approx_tokens
from app.llm.errors import ModelNotAvailableError, RequestTooLargeError
from app.llm.limits import estimate_tokens
from app.llm.registry import ModelSpec, Task
from app.llm.router import ModelRouter

_log = get_logger("app.agents.middleware")

#: Tokens left for the completion when deciding whether a prompt fits.
_DEFAULT_OUTPUT_RESERVE = 2_048
#: Marker left in place of content a trim had to cut mid-message.
_TRUNCATION_MARKER = "\n…[earlier content trimmed]"


@dataclass(frozen=True, slots=True)
class MiddlewareContext:
    """What middleware needs to know about the call it is shaping."""

    task: Task
    #: The model the router would prefer. Failover can land elsewhere, so a
    #: smaller fallback model may still refuse an oversized prompt — the guard
    #: reports that honestly rather than pretending the window is fixed.
    spec: ModelSpec
    #: Accumulated notes about what middleware changed, surfaced on the response.
    notes: dict[str, object]


type Next = Callable[[ChatRequest], Awaitable[ChatResponse]]
type Middleware = Callable[[ChatRequest, MiddlewareContext, Next], Awaitable[ChatResponse]]


# --------------------------------------------------------------------- secrets

#: Opt-in: a simulated persona's address is legitimate prompt content, so
#: redacting every email by default would corrupt the simulation.
EMAIL_PATTERN = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")


def redact(text: str, *, emails: bool = False) -> tuple[str, int]:
    """Replace credentials with markers. Returns the text and how many it replaced."""
    return _redact(text, extra=(("email", EMAIL_PATTERN),) if emails else ())


def scrub_secrets(*, emails: bool = False) -> Middleware:
    """Strip credentials before the request is sent, cached or traced."""

    async def middleware(
        request: ChatRequest, context: MiddlewareContext, call_next: Next
    ) -> ChatResponse:
        cleaned: list[ChatMessage] = []
        total = 0
        for message in request.messages:
            text, count = redact(message.content, emails=emails)
            total += count
            cleaned.append(message if count == 0 else ChatMessage(message.role, text))

        if total:
            _log.warning("middleware.redacted", task=context.task, redactions=total)
            context.notes["redactions"] = total
            request = replace(request, messages=tuple(cleaned))
        return await call_next(request)

    middleware.__name__ = "scrub_secrets"

    return middleware


# ------------------------------------------------------------------- the window


def _prompt_tokens(request: ChatRequest) -> int:
    return approx_tokens(request.prompt_chars)


def _window(spec: ModelSpec, reserve: int) -> int:
    return max(1, spec.context_tokens - reserve)


def trim_to_context(*, output_reserve: int = _DEFAULT_OUTPUT_RESERVE) -> Middleware:
    """Make the prompt fit, by dropping the oldest turns.

    System messages are never dropped — they carry the role and the output
    contract — and the newest turn is never dropped, since it is the actual
    request. If one message alone still overflows, its middle is cut and marked.
    """

    async def middleware(
        request: ChatRequest, context: MiddlewareContext, call_next: Next
    ) -> ChatResponse:
        limit = _window(context.spec, output_reserve + (request.max_output_tokens or 0))
        if _prompt_tokens(request) <= limit:
            return await call_next(request)

        system = [m for m in request.messages if m.role == "system"]
        rest = [m for m in request.messages if m.role != "system"]
        dropped = 0
        while (
            len(rest) > 1 and approx_tokens(sum(len(m.content) for m in [*system, *rest])) > limit
        ):
            rest.pop(0)
            dropped += 1

        kept = [*system, *rest]
        if approx_tokens(sum(len(m.content) for m in kept)) > limit:
            kept = _truncate_last(kept, limit)
            context.notes["truncated"] = True

        context.notes["dropped_messages"] = dropped
        _log.info(
            "middleware.trimmed",
            task=context.task,
            model=context.spec.name,
            dropped=dropped,
            limit=limit,
        )
        return await call_next(replace(request, messages=tuple(kept)))

    middleware.__name__ = "trim_to_context"

    return middleware


def _truncate_last(messages: list[ChatMessage], limit: int) -> list[ChatMessage]:
    """Cut the final message down to size, keeping its head and tail."""
    overhead = sum(len(m.content) for m in messages[:-1])
    budget = max(200, (limit * 4) - overhead - len(_TRUNCATION_MARKER))
    last = messages[-1]
    half = budget // 2
    shortened = f"{last.content[:half]}{_TRUNCATION_MARKER}{last.content[-half:]}"
    return [*messages[:-1], ChatMessage(last.role, shortened)]


def guard_request(*, max_prompt_tokens: int | None = None) -> Middleware:
    """Refuse a prompt that cannot fit, instead of paying a provider to say no."""

    async def middleware(
        request: ChatRequest, context: MiddlewareContext, call_next: Next
    ) -> ChatResponse:
        tokens = _prompt_tokens(request)
        ceiling = min(
            max_prompt_tokens or context.spec.context_tokens,
            _window(context.spec, request.max_output_tokens or 0),
        )
        if tokens > ceiling:
            raise RequestTooLargeError(
                f"Prompt is ~{tokens:,} tokens; {context.spec.name} allows {ceiling:,} here. "
                "Trim the context before sending.",
                model=context.spec.name,
                provider=context.spec.provider,
            )
        return await call_next(request)

    middleware.__name__ = "guard_request"

    return middleware


# ------------------------------------------------------------------ reporting


def record_shaping() -> Middleware:
    """Attach what middleware changed to the response and the current span.

    Works on the way out: the request-shaping middleware annotate the context
    before descending, so this sees everything they did regardless of where it
    sits in the chain. Listed last by convention, for readability.
    """

    async def middleware(
        request: ChatRequest, context: MiddlewareContext, call_next: Next
    ) -> ChatResponse:
        response = await call_next(request)
        if context.notes:
            response.metadata.update(context.notes)
            span = get_current_span()
            for key, value in context.notes.items():
                span.set_attribute(f"simufish.{key}", value)  # type: ignore[arg-type]
        return response

    middleware.__name__ = "record_shaping"

    return middleware


def sample_payloads(
    rate: float, *, max_chars: int = 2_000, chance: Callable[[], float] = random.random
) -> Middleware:
    """Log a sample of prompts and replies, for debugging a prompt in place.

    Off at rate 0, which is the default everywhere. List it innermost (last):
    it then logs exactly what reached the router, i.e. after `scrub_secrets`
    and trimming, and the log pipeline redacts again on the way out. Truncated,
    because a persona prompt runs to many kilobytes and log storage is not a
    transcript store; the ledger and the trace backend are.
    """

    def clip(text: str) -> str:
        return text if len(text) <= max_chars else text[:max_chars] + f"…[+{len(text) - max_chars}]"

    async def middleware(
        request: ChatRequest, context: MiddlewareContext, call_next: Next
    ) -> ChatResponse:
        response = await call_next(request)
        if rate > 0 and chance() < rate:
            _log.info(
                "llm.payload",
                task=context.task,
                model=response.model,
                prompt_version=request.prompt_version,
                messages=[{"role": m.role, "content": clip(m.content)} for m in request.messages],
                reply=clip(response.text),
                sample_rate=rate,
            )
        return response

    middleware.__name__ = "sample_payloads"

    return middleware


DEFAULT_MIDDLEWARE: tuple[Middleware, ...] = (
    # Secrets first: nothing downstream, including the cache and the trace
    # backend, should ever see the original. Trim before guard, so a long request
    # is fixed rather than rejected. Reporting is position-independent; last reads
    # best.
    scrub_secrets(),
    trim_to_context(),
    guard_request(),
    record_shaping(),
)


class LLMPipeline:
    """A router plus the middleware every call goes through."""

    def __init__(self, router: ModelRouter, middleware: Sequence[Middleware] | None = None) -> None:
        self._router = router
        self._middleware = tuple(DEFAULT_MIDDLEWARE if middleware is None else middleware)

    @property
    def router(self) -> ModelRouter:
        """The transport underneath. Use it for the ledger, budget and breakers —
        not to make calls, which would skip the middleware above."""
        return self._router

    @property
    def middleware_names(self) -> tuple[str, ...]:
        return tuple(getattr(m, "__name__", "anonymous") for m in self._middleware)

    async def complete(
        self, task: Task, request: ChatRequest, *, priority: int | None = None
    ) -> ChatResponse:
        candidates = self._router.candidates(task, excluded_families=request.excluded_families)
        if not candidates:
            raise ModelNotAvailableError("No model satisfies the required family separation.")
        context = MiddlewareContext(task=task, spec=candidates[0], notes={})

        async def terminal(final: ChatRequest) -> ChatResponse:
            return await self._router.complete(task, final, priority=priority)

        call_next: Next = terminal
        # Built back to front so the first middleware listed runs first.
        for middleware in reversed(self._middleware):
            call_next = _bind(middleware, context, call_next)
        return await call_next(request)

    def estimated_tokens(self, task: Task, request: ChatRequest) -> int:
        """What this request is expected to cost, for callers that budget ahead."""
        candidates = self._router.candidates(task, excluded_families=request.excluded_families)
        if not candidates:
            raise ModelNotAvailableError("No model satisfies the required family separation.")
        return estimate_tokens(request, candidates[0])


def _bind(middleware: Middleware, context: MiddlewareContext, call_next: Next) -> Next:
    async def bound(request: ChatRequest) -> ChatResponse:
        return await middleware(request, context, call_next)

    return bound
