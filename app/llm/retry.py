"""Retry policy: exponential backoff with full jitter, and nothing else.

Only errors the provider marked retryable are retried; a rejected API key or a
blocked prompt is returned immediately. `retry_after_s` from the provider always
wins over our own backoff — it knows when its window reopens.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.llm.errors import LLMError


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 4
    base_delay_s: float = 0.5
    max_delay_s: float = 30.0

    def delay_for(self, attempt: int, error: LLMError, rng: random.Random) -> float:
        """Full jitter: uniform(0, base * 2**n), floored by the provider's own hint.

        Full jitter (rather than equal jitter or plain exponential) is what keeps a
        fan-out of persona turns from retrying in lockstep after a shared 429.
        """
        window = min(self.base_delay_s * 2 ** (attempt - 1), self.max_delay_s)
        return max(error.retry_after_s or 0.0, rng.uniform(0.0, window))


async def with_retries[T](
    call: Callable[[], Awaitable[T]],
    *,
    policy: RetryPolicy,
    rng: random.Random | None = None,
    on_retry: Callable[[int, float, LLMError], None] | None = None,
) -> T:
    """Run `call`, retrying only retryable `LLMError`s. Re-raises the last error."""
    rng = rng or random.Random()
    for attempt in range(1, policy.max_attempts + 1):
        try:
            return await call()
        except LLMError as error:
            if not error.retryable or attempt == policy.max_attempts:
                error.details["attempts"] = attempt
                raise
            delay = policy.delay_for(attempt, error, rng)
            if on_retry:
                on_retry(attempt, delay, error)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable: the loop either returns or raises")
