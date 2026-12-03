"""The router: one entry point that turns a task into a completed call.

Every call goes through the same five gates, in this order:

  1. candidates   — the task's model, then the failover chain
  2. cache        — a recorded response short-circuits everything below
  3. budget       — refuse if this run has spent its token ceiling
  4. breakers     — skip a model or provider that is currently failing
  5. admission    — wait for RPM/TPM capacity by priority; refuse if RPD is gone
  6. retries      — full-jitter backoff, retryable errors only
  7. failover     — on exhaustion, try the next candidate

Every outcome is written to the token ledger, so cost is answerable from data,
and wrapped in an OpenTelemetry span so it is answerable from a trace too.

The cache sits *above* admission control: a replay costs the provider nothing, so
it must not spend a free-tier quota or trip a breaker.

The path taken is recorded on every response, so a surprising answer can always
be traced to the model that actually produced it.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass

from opentelemetry.trace import Span
from pydantic import JsonValue

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.tracing import (
    GEN_AI_FINISH_REASON,
    GEN_AI_INPUT_TOKENS,
    GEN_AI_OPERATION,
    GEN_AI_OUTPUT_TOKENS,
    GEN_AI_REQUEST_MODEL,
    GEN_AI_RESPONSE_MODEL,
    GEN_AI_SYSTEM,
    get_tracer,
)
from app.llm.base import ChatRequest, ChatResponse
from app.llm.breaker import BreakerRegistry
from app.llm.budget import BudgetGuard, CallContext, current_context
from app.llm.cache import CacheStore, ResponseCache
from app.llm.errors import AllCandidatesFailedError, BudgetExhaustedError, LLMError
from app.llm.ledger import InMemoryLedger, LedgerSink, entry_for_response, failure_entry
from app.llm.limits import DailyCounterStore, RateLimiter, estimate_tokens
from app.llm.pool import ProviderPool
from app.llm.providers import is_configured
from app.llm.registry import FAILOVER_ORDER, PROVIDER_DEFAULTS, TASK_PRIORITY, ModelSpec, Task
from app.llm.retry import RetryPolicy, with_retries

_log = get_logger("app.llm.router")
_tracer = get_tracer("app.llm.router")


def _route_summary(route: list[RouteStep]) -> str:
    return " -> ".join(f"{step.model}:{step.outcome}" for step in route)


def _annotate(
    span: Span, spec: ModelSpec, response: ChatResponse, route: list[RouteStep], *, attempts: int
) -> None:
    """Record the outcome of a routed call on its span."""
    cache_hit = bool(response.metadata.get("cache_hit", False))
    span.set_attributes(
        {
            GEN_AI_SYSTEM: response.provider,
            GEN_AI_RESPONSE_MODEL: response.model,
            GEN_AI_INPUT_TOKENS: response.usage.input_tokens,
            GEN_AI_OUTPUT_TOKENS: response.usage.output_tokens,
            GEN_AI_FINISH_REASON: response.finish_reason or "",
            "simufish.cache_hit": cache_hit,
            "simufish.attempts": attempts,
            "simufish.failed_over": len(route) > 1,
            "simufish.route": _route_summary(route),
            "simufish.cost_usd": 0.0
            if cache_hit
            else spec.notional_cost_usd(response.usage.input_tokens, response.usage.output_tokens),
        }
    )


def _attempt_count(details: dict[str, object]) -> int:
    """How many attempts a failed call made, as recorded by the retry helper."""
    attempts = details.get("attempts")
    return attempts if isinstance(attempts, int) else 1


@dataclass(frozen=True, slots=True)
class RouteStep:
    """One candidate's outcome, for the audit trail on the response."""

    model: str
    provider: str
    outcome: str
    attempts: int = 0
    detail: str | None = None


class ModelRouter:
    def __init__(
        self,
        settings: Settings,
        pool: ProviderPool,
        *,
        counters: DailyCounterStore | None = None,
        cache_store: CacheStore | None = None,
        cache: ResponseCache | None = None,
        ledger: LedgerSink | None = None,
        budget: BudgetGuard | None = None,
        limiter: RateLimiter | None = None,
        breakers: BreakerRegistry | None = None,
        policy: RetryPolicy | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._settings = settings
        self._pool = pool
        self._cache = cache or ResponseCache(settings.llm_mode, cache_store)
        self._ledger = ledger or InMemoryLedger()
        self._budget = budget or BudgetGuard(
            self._ledger,
            ceiling=settings.run_token_ceiling,
            warn_fraction=settings.run_token_warn_fraction,
        )
        self._limiter = limiter or RateLimiter(counters=counters)
        self._breakers = breakers or BreakerRegistry(
            failure_threshold=settings.llm_breaker_failures,
            cooldown_s=settings.llm_breaker_cooldown_s,
            provider_failure_threshold=settings.llm_provider_breaker_failures,
        )
        self._policy = policy or RetryPolicy(
            max_attempts=settings.llm_max_attempts,
            base_delay_s=settings.llm_backoff_base_s,
            max_delay_s=settings.llm_backoff_max_s,
        )
        self._rng = rng or random.Random()

    @property
    def cache(self) -> ResponseCache:
        return self._cache

    @property
    def ledger(self) -> LedgerSink:
        return self._ledger

    @property
    def budget(self) -> BudgetGuard:
        return self._budget

    @property
    def limiter(self) -> RateLimiter:
        return self._limiter

    @property
    def breakers(self) -> BreakerRegistry:
        return self._breakers

    @property
    def provenance_settings(self) -> dict[str, JsonValue]:
        """Explicit safe policy projection; never dump credential-bearing Settings."""
        return {
            "cache_mode": self.cache.mode,
            "cache_enabled": self.cache.enabled,
            "retry": asdict(self._policy),
            "request_timeout_s": self._settings.llm_request_timeout_s,
            "breaker_failures": self._settings.llm_breaker_failures,
            "provider_breaker_failures": self._settings.llm_provider_breaker_failures,
            "breaker_cooldown_s": self._settings.llm_breaker_cooldown_s,
        }

    def candidates(self, task: Task, *, excluded_families: tuple[str, ...] = ()) -> list[ModelSpec]:
        """The preferred model first, then one default per other provider.

        Deliberately *not* filtered by which providers have credentials. A
        recorded response is served from the cache without contacting anyone, so
        filtering here would make a recording unreachable in an environment with
        no keys — which is exactly what CI is. Credentials are checked in the
        loop, after the cache, and reported in the route like any other skip.
        """
        preferred = self._pool.registry.resolve(task, override=self._pool.override)
        chain = [preferred]
        if self._settings.llm_failover and self._pool.override is None:
            chain += [
                self._pool.registry.get(PROVIDER_DEFAULTS[provider])
                for provider in FAILOVER_ORDER
                if provider != preferred.provider
            ]
        return [spec for spec in chain if spec.family not in excluded_families]

    async def _write_ledger(
        self,
        task: Task,
        spec: ModelSpec,
        response: ChatResponse,
        *,
        attempts: int,
        failed_over: bool,
        prompt_version: str | None,
    ) -> None:
        context = current_context()
        if prompt_version is None:
            # Not fatal — some calls legitimately have no template — but it must be
            # visible, or unattributed spend accumulates unnoticed.
            _log.warning("llm.unattributed_call", task=task, model=spec.name)
        entry = entry_for_response(
            task=task,
            spec=spec,
            response=response,
            attempts=attempts,
            failed_over=failed_over,
            run_id=context.run_id,
            agent_id=context.agent_id,
            prompt_version=prompt_version,
            structured_attempt=context.structured_attempt,
        )
        await self._ledger.record(entry)
        await self._budget.record(context.run_id, entry.billable_tokens)

    async def _call(
        self, spec: ModelSpec, request: ChatRequest, priority: int
    ) -> tuple[ChatResponse, int]:
        """One candidate, with admission control and retries. Raises `LLMError`."""
        limiter = self._limiter.for_spec(spec)
        provider = self._pool.provider(spec.name)
        attempts = 0

        async def attempt() -> ChatResponse:
            nonlocal attempts
            attempts += 1
            cost = estimate_tokens(request, spec)
            with _tracer.start_as_current_span("simufish.llm.attempt") as attempt_span:
                attempt_span.set_attributes(
                    {
                        GEN_AI_SYSTEM: spec.provider,
                        GEN_AI_REQUEST_MODEL: spec.name,
                        "simufish.attempt": attempts,
                        "simufish.estimated_tokens": cost,
                    }
                )
                return await run_attempt(attempt_span, cost)

        async def run_attempt(attempt_span: Span, cost: int) -> ChatResponse:
            await limiter.acquire(priority=priority, cost=cost)
            try:
                response = await provider.complete(request)
            except LLMError as error:
                # Breakers count calls, not candidates: three failed attempts are
                # three pieces of evidence that this model is unwell.
                self._breakers.record_failure(provider=spec.provider, model=spec.name, error=error)
                raise
            self._breakers.record_success(provider=spec.provider, model=spec.name)
            # The estimate paid for the TPM bucket; settle up with real usage.
            limiter.reconcile(estimated=cost, actual=response.usage.total_tokens)
            attempt_span.set_attribute(GEN_AI_OUTPUT_TOKENS, response.usage.output_tokens)
            return response

        def log_retry(attempt_number: int, delay: float, error: LLMError) -> None:
            _log.info(
                "llm.retry",
                model=spec.name,
                attempt=attempt_number,
                delay_s=round(delay, 2),
                error=error.code,
            )

        response = await with_retries(
            attempt, policy=self._policy, rng=self._rng, on_retry=log_retry
        )
        await self._cache.put(spec, request, response)
        return response, attempts

    async def complete(
        self, task: Task, request: ChatRequest, *, priority: int | None = None
    ) -> ChatResponse:
        """Complete `request` for `task`, or raise `AllCandidatesFailedError`."""
        priority = TASK_PRIORITY[task] if priority is None else priority
        context = current_context()
        route: list[RouteStep] = []

        with _tracer.start_as_current_span(f"simufish.llm.{task}") as span:
            span.set_attributes(
                {
                    GEN_AI_OPERATION: "chat",
                    "simufish.task": task,
                    "simufish.priority": priority,
                    "simufish.prompt_version": request.prompt_version or "",
                    "simufish.run_id": str(context.run_id) if context.run_id else "",
                    "simufish.agent_id": context.agent_id or "",
                }
            )
            return await self._route(task, request, priority, context, route, span)

    async def _route(
        self,
        task: Task,
        request: ChatRequest,
        priority: int,
        context: CallContext,
        route: list[RouteStep],
        span: Span,
    ) -> ChatResponse:
        last_error: LLMError | None = None

        for spec in self.candidates(task, excluded_families=request.excluded_families):
            if (replayed := await self._cache.get(spec, request)) is not None:
                route.append(RouteStep(spec.name, spec.provider, "cache_hit"))
                replayed.metadata.update(
                    task=task,
                    priority=priority,
                    attempts=0,
                    failed_over=len(route) > 1,
                    route=[asdict(step) for step in route],
                )
                await self._write_ledger(
                    task,
                    spec,
                    replayed,
                    attempts=0,
                    failed_over=len(route) > 1,
                    prompt_version=request.prompt_version,
                )
                _annotate(span, spec, replayed, route, attempts=0)
                return replayed

            if not self._cache.may_call_provider:
                # replay_only: never reach a provider. A later candidate may still
                # have a recording, because the original call may have failed over.
                # Keep the first miss: the model the caller actually asked for is
                # the useful one to name, not whichever fallback was checked last.
                last_error = last_error or self._cache.miss(spec, request)
                route.append(RouteStep(spec.name, spec.provider, "cache_miss"))
                continue

            # Checked here, after the cache: a replay is free, so a run that is out
            # of budget can still be replayed. Raises out of the loop — failing over
            # would spend another provider's capacity on a budget that is already gone.
            await self._budget.check(context.run_id)

            if not is_configured(spec.provider, self._settings):
                # Checked after the cache, which needs no credentials at all.
                route.append(RouteStep(spec.name, spec.provider, "provider_not_configured"))
                continue

            if not self._breakers.allow(provider=spec.provider, model=spec.name):
                route.append(
                    RouteStep(
                        spec.name,
                        spec.provider,
                        "skipped_circuit_open",
                        detail=self._breakers.blocked_reason(
                            provider=spec.provider, model=spec.name
                        ),
                    )
                )
                continue

            try:
                response, attempts = await self._call(spec, request, priority)
            except BudgetExhaustedError:
                raise
            except LLMError as error:
                last_error = error
                attempts = _attempt_count(error.details)
                route.append(
                    RouteStep(spec.name, spec.provider, error.code, attempts, error.message)
                )
                _log.warning(
                    "llm.candidate_failed",
                    task=task,
                    model=spec.name,
                    error=error.code,
                    attempts=attempts,
                )
                continue

            route.append(RouteStep(spec.name, spec.provider, "ok", attempts))
            failed_over = len(route) > 1
            response.metadata.update(
                task=task,
                priority=priority,
                attempts=attempts,
                failed_over=failed_over,
                route=[asdict(step) for step in route],
            )
            await self._write_ledger(
                task,
                spec,
                response,
                attempts=attempts,
                failed_over=failed_over,
                prompt_version=request.prompt_version,
            )
            _annotate(span, spec, response, route, attempts=attempts)
            return response

        # One ledger row per `complete()` call, recording the error the caller
        # actually sees; each candidate's own failure is already in the route.
        terminal = self._terminal_error(task, route, last_error)
        # The span's own context manager records the exception and sets ERROR when
        # this propagates; we add the machine-readable code and the path tried.
        span.set_attributes(
            {"simufish.route": _route_summary(route), "simufish.error_code": terminal.code}
        )
        if last_error is not None:
            await self._ledger.record(
                failure_entry(
                    task=task,
                    spec=self.candidates(task)[0],
                    outcome=terminal.code,
                    attempts=sum(step.attempts for step in route),
                    run_id=context.run_id,
                    agent_id=context.agent_id,
                    prompt_version=request.prompt_version,
                    structured_attempt=context.structured_attempt,
                )
            )
        raise terminal

    @staticmethod
    def _terminal_error(
        task: Task, route: list[RouteStep], last_error: LLMError | None
    ) -> LLMError:
        """The error to raise once every candidate is spent."""
        if last_error is not None and route and all(s.outcome == "cache_miss" for s in route):
            # Nothing was tried but the cache: surface the actionable error rather
            # than a generic "everything failed".
            return last_error.with_route([asdict(step) for step in route])
        return AllCandidatesFailedError(
            f"No model could serve {task!r}: "
            + ", ".join(f"{step.model} -> {step.outcome}" for step in route),
            provider=last_error.provider if last_error else None,
            model=last_error.model if last_error else None,
            cause=last_error.code if last_error else None,
        ).with_route([asdict(step) for step in route])
