"""Retries: backoff with full jitter, and a hard refusal to retry what cannot work."""

from __future__ import annotations

import random

import pytest
from app.llm.errors import (
    ContentBlockedError,
    MalformedResponseError,
    ProviderAuthError,
    RateLimitedError,
)
from app.llm.retry import RetryPolicy, with_retries

POLICY = RetryPolicy(max_attempts=4, base_delay_s=0.01, max_delay_s=0.05)


async def test_a_retryable_error_is_retried_until_it_succeeds() -> None:
    calls = 0

    async def flaky() -> str:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise MalformedResponseError("empty")
        return "ok"

    assert await with_retries(flaky, policy=POLICY) == "ok"
    assert calls == 3


async def test_a_non_retryable_error_fails_on_the_first_attempt() -> None:
    calls = 0

    async def forbidden() -> str:
        nonlocal calls
        calls += 1
        raise ProviderAuthError("bad key")

    with pytest.raises(ProviderAuthError):
        await with_retries(forbidden, policy=POLICY)
    assert calls == 1


async def test_blocked_content_is_never_retried() -> None:
    """The same prompt will be blocked again; only failover can help."""
    with pytest.raises(ContentBlockedError):
        await with_retries(_always(ContentBlockedError("safety")), policy=POLICY)


async def test_attempts_are_capped_and_recorded() -> None:
    with pytest.raises(RateLimitedError) as caught:
        await with_retries(_always(RateLimitedError("429")), policy=POLICY)
    assert caught.value.details["attempts"] == POLICY.max_attempts


async def test_retry_callback_sees_each_backoff() -> None:
    seen: list[tuple[int, float]] = []

    await with_retries(
        _fails_once(),
        policy=POLICY,
        on_retry=lambda attempt, delay, _error: seen.append((attempt, delay)),
    )
    assert [attempt for attempt, _ in seen] == [1]
    assert seen[0][1] <= POLICY.base_delay_s


def test_full_jitter_stays_inside_the_exponential_window() -> None:
    policy = RetryPolicy(base_delay_s=1.0, max_delay_s=8.0)
    rng = random.Random(0)
    error = RateLimitedError("429")
    for attempt, ceiling in ((1, 1.0), (2, 2.0), (3, 4.0), (4, 8.0), (9, 8.0)):
        delays = [policy.delay_for(attempt, error, rng) for _ in range(50)]
        assert all(0.0 <= d <= ceiling for d in delays)
        assert max(delays) > ceiling / 2, "jitter should use the whole window"


def test_the_providers_own_retry_after_wins_over_our_backoff() -> None:
    policy = RetryPolicy(base_delay_s=0.5, max_delay_s=1.0)
    error = RateLimitedError("429", retry_after_s=42.0)
    assert policy.delay_for(1, error, random.Random(0)) == 42.0


def _always(error: Exception):
    async def call() -> str:
        raise error

    return call


def _fails_once():
    state = {"calls": 0}

    async def call() -> str:
        state["calls"] += 1
        if state["calls"] == 1:
            raise RateLimitedError("429")
        return "ok"

    return call
