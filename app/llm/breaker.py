"""Two-tier circuit breakers: one per model, one per provider.

A model that keeps failing should stop being called, but so should an entire
provider that is down — otherwise every model behind it burns its retry budget
discovering the same outage. Both tiers must be closed for a call to proceed.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from app.llm.errors import LLMError, ProviderAuthError, ProviderNotConfiguredError

State = Literal["closed", "open", "half_open"]

#: An auth failure will not fix itself with another call: open immediately.
_FATAL = (ProviderAuthError, ProviderNotConfiguredError)


@dataclass(slots=True)
class CircuitBreaker:
    """Closed -> open after repeated failures -> half-open probe -> closed or open."""

    name: str
    failure_threshold: int = 4
    cooldown_s: float = 30.0
    max_cooldown_s: float = 300.0
    clock: Callable[[], float] = time.monotonic
    failures: int = field(default=0, init=False)
    opened_at: float | None = field(default=None, init=False)
    consecutive_opens: int = field(default=0, init=False)
    probing: bool = field(default=False, init=False)

    @property
    def current_cooldown_s(self) -> float:
        """Each reopen waits longer, so a long outage is not polled hard."""
        factor = 2 ** max(0, self.consecutive_opens - 1)
        return min(self.cooldown_s * factor, self.max_cooldown_s)

    @property
    def state(self) -> State:
        if self.opened_at is None:
            return "closed"
        if self.clock() - self.opened_at < self.current_cooldown_s:
            return "open"
        return "half_open"

    def allow(self) -> bool:
        """True if a call may proceed. In half-open, admits exactly one probe."""
        state = self.state
        if state == "closed":
            return True
        if state == "open":
            return False
        if self.probing:
            return False
        self.probing = True
        return True

    def retry_after_s(self) -> float:
        if self.opened_at is None:
            return 0.0
        return max(0.0, self.current_cooldown_s - (self.clock() - self.opened_at))

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None
        self.consecutive_opens = 0
        self.probing = False

    def record_failure(self, error: BaseException | None = None) -> None:
        self.probing = False
        self.failures += 1
        if isinstance(error, _FATAL) or self.failures >= self.failure_threshold:
            self._open()

    def _open(self) -> None:
        self.opened_at = self.clock()
        self.consecutive_opens += 1
        self.failures = 0


class BreakerRegistry:
    """The two tiers, keyed by model name and by provider."""

    def __init__(
        self,
        *,
        failure_threshold: int = 4,
        cooldown_s: float = 30.0,
        provider_failure_threshold: int = 8,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = (failure_threshold, cooldown_s, provider_failure_threshold)
        self._clock = clock
        self._breakers: dict[str, CircuitBreaker] = {}

    def _get(self, key: str, threshold: int) -> CircuitBreaker:
        if key not in self._breakers:
            self._breakers[key] = CircuitBreaker(
                name=key,
                failure_threshold=threshold,
                cooldown_s=self._settings[1],
                clock=self._clock,
            )
        return self._breakers[key]

    def model(self, model: str) -> CircuitBreaker:
        return self._get(f"model:{model}", self._settings[0])

    def provider(self, provider: str) -> CircuitBreaker:
        return self._get(f"provider:{provider}", self._settings[2])

    def allow(self, *, provider: str, model: str) -> bool:
        """Both tiers must admit, and a half-open probe is never wasted.

        If the provider tier grants its single probe but the model tier refuses,
        the probe is handed back — the provider was willing, the model was not.
        """
        provider_breaker = self.provider(provider)
        if not provider_breaker.allow():
            return False
        if not self.model(model).allow():
            provider_breaker.probing = False
            return False
        return True

    def record_success(self, *, provider: str, model: str) -> None:
        self.provider(provider).record_success()
        self.model(model).record_success()

    def record_failure(self, *, provider: str, model: str, error: LLMError | None = None) -> None:
        self.provider(provider).record_failure(error)
        self.model(model).record_failure(error)

    def blocked_reason(self, *, provider: str, model: str) -> str | None:
        for breaker in (self.provider(provider), self.model(model)):
            if breaker.state == "open":
                return f"{breaker.name} circuit open for {breaker.retry_after_s():.0f}s"
        return None

    def snapshot(self) -> dict[str, str]:
        return {name: breaker.state for name, breaker in self._breakers.items()}
