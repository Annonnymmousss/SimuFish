"""Admission control: bucket maths, priority ordering, and daily quotas.

The clock is injected everywhere, so these tests assert real rate-limit behaviour
without sleeping for minutes.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from app.llm.base import ChatMessage, ChatRequest
from app.llm.errors import DailyQuotaExhaustedError
from app.llm.limits import (
    Bucket,
    InMemoryDailyCounters,
    ModelLimiter,
    RateLimiter,
    estimate_tokens,
)
from app.llm.registry import MODEL_SPECS, ModelSpec

REQUEST = ChatRequest(messages=(ChatMessage(role="user", content="x" * 400),))


class FakeClock:
    """A monotonic clock we advance by hand, plus a sleeper that advances it.

    Injecting both means every rate-limit test runs instantly and deterministically
    instead of waiting on wall-clock minutes.
    """

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

    async def sleep(self, seconds: float) -> None:
        self.advance(seconds)
        await asyncio.sleep(0)


def spec(**overrides: object) -> ModelSpec:
    base = {
        "name": "test-model",
        "provider": "ollama",
        "family": "test",
        "context_tokens": 100_000,
    }
    return ModelSpec(**{**base, **overrides})  # type: ignore[arg-type]


# --------------------------------------------------------------------- buckets


def test_bucket_refills_continuously() -> None:
    bucket = Bucket.per_minute(60, now=0.0)
    bucket.consume(0.0, 60)
    assert bucket.wait_for(0.0, 1) == pytest.approx(1.0)  # 60/min = 1/s
    assert bucket.wait_for(10.0, 1) == 0.0


def test_bucket_never_deadlocks_on_an_oversized_request() -> None:
    """A single request larger than the whole bucket must still become admissible."""
    bucket = Bucket.per_minute(100, now=0.0)
    assert bucket.wait_for(0.0, 10_000) == 0.0


def test_bucket_reconciliation_moves_both_ways() -> None:
    bucket = Bucket.per_minute(1000, now=0.0)
    bucket.consume(0.0, 500)
    bucket.adjust(0.0, 200)  # we under-estimated by 200 tokens
    assert bucket.level == pytest.approx(300)
    bucket.adjust(0.0, -100)  # ...and over-estimated by 100
    assert bucket.level == pytest.approx(400)


def test_token_estimate_is_prompt_plus_capped_output() -> None:
    small = spec(max_output_tokens=50)
    request = ChatRequest(messages=REQUEST.messages, max_output_tokens=10_000)
    assert estimate_tokens(request, small) == 100 + 50  # 400 chars / 4, output clamped


# ------------------------------------------------------------------- admission


async def test_requests_wait_for_rpm_capacity_instead_of_failing() -> None:
    clock = FakeClock()
    limiter = ModelLimiter(spec=spec(rpm=2), counters=InMemoryDailyCounters(), clock=clock)

    await limiter.acquire(priority=10, cost=1)
    await limiter.acquire(priority=10, cost=1)  # bucket now empty

    third = asyncio.ensure_future(limiter.acquire(priority=10, cost=1))
    await asyncio.sleep(0)
    assert not third.done()  # queued, not rejected

    clock.advance(30)  # 2/min => one token every 30s
    await asyncio.wait_for(third, timeout=2)


async def test_queue_is_served_by_priority_not_arrival() -> None:
    clock = FakeClock()
    limiter = ModelLimiter(
        spec=spec(rpm=1), counters=InMemoryDailyCounters(), clock=clock, sleep=clock.sleep
    )
    await limiter.acquire(priority=0, cost=1)  # consume the only token

    order: list[str] = []

    async def caller(label: str, priority: int) -> None:
        await limiter.acquire(priority=priority, cost=1)
        order.append(label)

    low = asyncio.ensure_future(caller("report", 60))
    await asyncio.sleep(0)
    high = asyncio.ensure_future(caller("persona", 10))
    await asyncio.sleep(0)
    assert limiter.queue_depth == 2

    await asyncio.wait_for(asyncio.gather(low, high), timeout=3)
    assert order == ["persona", "report"]


async def test_token_budget_blocks_before_the_request_budget() -> None:
    clock = FakeClock()
    limiter = ModelLimiter(
        spec=spec(rpm=100, tpm=1_000), counters=InMemoryDailyCounters(), clock=clock
    )
    await limiter.acquire(priority=10, cost=900)

    queued = asyncio.ensure_future(limiter.acquire(priority=10, cost=900))
    await asyncio.sleep(0)
    assert not queued.done()

    clock.advance(60)
    await asyncio.wait_for(queued, timeout=2)


async def test_cancelled_waiters_do_not_block_the_queue() -> None:
    clock = FakeClock()
    limiter = ModelLimiter(spec=spec(rpm=1), counters=InMemoryDailyCounters(), clock=clock)
    await limiter.acquire(priority=10, cost=1)

    abandoned = asyncio.ensure_future(limiter.acquire(priority=1, cost=1))
    await asyncio.sleep(0)
    abandoned.cancel()
    survivor = asyncio.ensure_future(limiter.acquire(priority=50, cost=1))
    await asyncio.sleep(0)

    clock.advance(600)
    await asyncio.wait_for(survivor, timeout=3)


# ----------------------------------------------------------------- daily quota


async def test_daily_quota_raises_once_spent() -> None:
    limiter = ModelLimiter(spec=spec(rpd=2), counters=InMemoryDailyCounters(), clock=FakeClock())
    await limiter.acquire(priority=10, cost=1)
    await limiter.acquire(priority=10, cost=1)
    assert await limiter.remaining_today() == 0
    with pytest.raises(DailyQuotaExhaustedError, match="requests for"):
        await limiter.acquire(priority=10, cost=1)


async def test_daily_count_survives_a_restart() -> None:
    """The persisted counter is what stops a restart handing us a fresh allowance."""
    counters = InMemoryDailyCounters()  # stands in for the Postgres store
    first = ModelLimiter(spec=spec(rpd=3), counters=counters, clock=FakeClock())
    await first.acquire(priority=10, cost=1)
    await first.acquire(priority=10, cost=1)

    restarted = ModelLimiter(spec=spec(rpd=3), counters=counters, clock=FakeClock())
    assert await restarted.remaining_today() == 1
    await restarted.acquire(priority=10, cost=1)
    with pytest.raises(DailyQuotaExhaustedError):
        await restarted.acquire(priority=10, cost=1)


async def test_quota_resets_on_the_model_s_own_timezone_boundary() -> None:
    """Gemini's free tier rolls over at midnight US Pacific, not UTC."""
    moment = datetime(2026, 10, 17, 6, 30, tzinfo=ZoneInfo("UTC"))  # 23:30 PT, previous day

    def wall_clock(tz: ZoneInfo) -> datetime:
        return moment.astimezone(tz)

    pacific = spec(rpd=1, rpd_reset_tz="America/Los_Angeles")
    counters = InMemoryDailyCounters()
    limiter = ModelLimiter(
        spec=pacific, counters=counters, clock=FakeClock(), wall_clock=wall_clock
    )
    await limiter.acquire(priority=10, cost=1)
    assert limiter.today.isoformat() == "2026-10-16"

    moment = datetime(2026, 10, 17, 8, 0, tzinfo=ZoneInfo("UTC"))  # 01:00 PT, next day
    assert await limiter.remaining_today() == 1
    await limiter.acquire(priority=10, cost=1)


async def test_unlimited_models_never_block() -> None:
    limiter = ModelLimiter(spec=spec(), counters=InMemoryDailyCounters(), clock=FakeClock())
    for _ in range(50):
        await limiter.acquire(priority=10, cost=10_000)
    assert await limiter.remaining_today() is None


# ----------------------------------------------------------- the exit criterion


async def test_a_hundred_concurrent_calls_are_paced_by_the_minute_limit() -> None:
    """Phase 1 exit criterion: a fan-out queues and is paced, it never floods.

    Asserted on elapsed (fake) time rather than per-admission timestamps: a
    continuation records the clock whenever the event loop happens to resume it,
    so only the total pacing is a scheduling-independent fact. 100 calls at
    30 rpm must take at least (100 - burst) / 30 minutes.
    """
    clock = FakeClock()
    limiter = RateLimiter(counters=InMemoryDailyCounters(), clock=clock, sleep=clock.sleep)
    model = MODEL_SPECS["openai/gpt-oss-20b"]  # 30 rpm
    assert model.rpm
    model_limiter = limiter.for_spec(model)

    async def call() -> None:
        await model_limiter.acquire(priority=10, cost=100)

    started = clock.now
    await asyncio.wait_for(
        asyncio.gather(*(asyncio.ensure_future(call()) for _ in range(100))), timeout=10
    )

    elapsed = clock.now - started
    required = (100 - model.rpm) * 60.0 / model.rpm  # one burst, then paced
    assert elapsed >= required, f"100 calls finished in {elapsed:.0f}s, faster than {required:.0f}s"
    assert model.rpd and await model_limiter.remaining_today() == model.rpd - 100


async def test_one_bucket_per_model_so_models_do_not_starve_each_other() -> None:
    clock = FakeClock()
    limiter = RateLimiter(counters=InMemoryDailyCounters(), clock=clock, sleep=clock.sleep)
    flash = limiter.for_spec(MODEL_SPECS["gemini-3.8-flash"])  # 5 rpm
    groq = limiter.for_spec(MODEL_SPECS["openai/gpt-oss-20b"])  # 30 rpm

    for _ in range(5):
        await flash.acquire(priority=10, cost=10)
    assert flash.queue_depth == 0

    # Flash is now empty; Groq must be unaffected.
    started = clock.now
    await groq.acquire(priority=10, cost=10)
    assert clock.now == started
