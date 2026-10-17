"""The router: one entry point that turns a task into a completed call.

Every call goes through the same five gates, in this order:

  1. candidates   — the task's model, then the failover chain
  2. cache        — a recorded response short-circuits everything below
  3. breakers     — skip a model or provider that is currently failing
  4. admission    — wait for RPM/TPM capacity by priority; refuse if RPD is gone
  5. retries      — full-jitter backoff, retryable errors only
  6. failover     — on exhaustion, try the next candidate

The cache sits *above* admission control: a replay costs the provider nothing, so
it must not spend a free-tier quota or trip a breaker.

The path taken is recorded on every response, so a surprising answer can always
be traced to the model that actually produced it.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass

from app.core.config import Settings
from app.core.logging import get_logger
from app.llm.base import ChatRequest, ChatResponse
from app.llm.breaker import BreakerRegistry
from app.llm.cache import CacheStore, ResponseCache
from app.llm.errors import AllCandidatesFailedError, LLMError
from app.llm.limits import DailyCounterStore, RateLimiter, estimate_tokens
from app.llm.pool import ProviderPool
from app.llm.registry import FAILOVER_ORDER, PROVIDER_DEFAULTS, TASK_PRIORITY, ModelSpec, Task
from app.llm.retry import RetryPolicy, with_retries

_log = get_logger("app.llm.router")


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
        limiter: RateLimiter | None = None,
        breakers: BreakerRegistry | None = None,
        policy: RetryPolicy | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._settings = settings
        self._pool = pool
        self._cache = cache or ResponseCache(settings.llm_mode, cache_store)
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
    def limiter(self) -> RateLimiter:
        return self._limiter

    @property
    def breakers(self) -> BreakerRegistry:
        return self._breakers

    def candidates(self, task: Task) -> list[ModelSpec]:
        """The preferred model first, then one default per other configured provider."""
        preferred = self._pool.registry.resolve(task, override=self._pool.override)
        chain = [preferred]
        if self._settings.llm_failover and self._pool.override is None:
            configured = set(self._pool.configured_providers())
            chain += [
                self._pool.registry.get(PROVIDER_DEFAULTS[provider])
                for provider in FAILOVER_ORDER
                if provider != preferred.provider and provider in configured
            ]
        return chain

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
        route: list[RouteStep] = []
        last_error: LLMError | None = None

        for spec in self.candidates(task):
            if (replayed := await self._cache.get(spec, request)) is not None:
                route.append(RouteStep(spec.name, spec.provider, "cache_hit"))
                replayed.metadata.update(
                    task=task,
                    priority=priority,
                    attempts=0,
                    failed_over=len(route) > 1,
                    route=[asdict(step) for step in route],
                )
                return replayed

            if not self._cache.may_call_provider:
                # replay_only: never reach a provider. A later candidate may still
                # have a recording, because the original call may have failed over.
                # Keep the first miss: the model the caller actually asked for is
                # the useful one to name, not whichever fallback was checked last.
                last_error = last_error or self._cache.miss(spec, request)
                route.append(RouteStep(spec.name, spec.provider, "cache_miss"))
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
            response.metadata.update(
                task=task,
                priority=priority,
                attempts=attempts,
                failed_over=len(route) > 1,
                route=[asdict(step) for step in route],
            )
            return response

        if last_error is not None and route and all(step.outcome == "cache_miss" for step in route):
            # Nothing was tried but the cache: surface the actionable error, not a
            # generic "everything failed".
            raise last_error.with_route([asdict(step) for step in route])

        raise AllCandidatesFailedError(
            f"No model could serve {task!r}: "
            + ", ".join(f"{step.model} -> {step.outcome}" for step in route),
            provider=last_error.provider if last_error else None,
            model=last_error.model if last_error else None,
            cause=last_error.code if last_error else None,
        ).with_route([asdict(step) for step in route])
