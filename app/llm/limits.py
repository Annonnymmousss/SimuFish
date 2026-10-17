"""Rate limiting: per-minute, per-day and token budgets, with priority admission.

Free tiers are the binding constraint of this project (one model allows ~5 requests
a minute and 20 a day), so admission control is not an afterthought — it decides
whether a 15-round simulation finishes at all.

Three limits per (provider, model), all declared in the registry:
  * RPM and TPM — in-memory token buckets, refilled continuously. A full bucket
    allows one burst of `rpm` calls before settling to the sustained rate; a
    provider with a strict sliding window may 429 once there, which the router's
    retries absorb.
  * RPD         — a daily counter persisted so a restart cannot reset it

When capacity is short, waiters are served by priority rather than arrival order:
a persona turn that blocks the simulation loop outranks a reflection.
"""

from __future__ import annotations

import asyncio
import heapq
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from app.llm.base import ChatRequest, approx_tokens
from app.llm.errors import DailyQuotaExhaustedError
from app.llm.registry import ModelSpec

#: Injected in tests so bucket maths needs no sleeping.
MonotonicClock = Callable[[], float]
#: Separate from the monotonic clock: daily quotas reset on a wall-clock date.
WallClock = Callable[[ZoneInfo], datetime]
#: Injected alongside the clock so tests can advance time instead of waiting.
Sleeper = Callable[[float], Awaitable[None]]

#: Never sleep longer than this in one go, so a newly arrived high-priority
#: request is noticed promptly.
_MAX_SLEEP_S = 1.0
#: What we assume a completion will cost when the caller sets no ceiling.
_ASSUMED_OUTPUT_TOKENS = 800


def _now(tz: ZoneInfo) -> datetime:
    return datetime.now(tz)


def estimate_tokens(request: ChatRequest, spec: ModelSpec) -> int:
    """Pre-call estimate for the TPM bucket; reconciled with real usage after."""
    output = request.max_output_tokens or _ASSUMED_OUTPUT_TOKENS
    if spec.max_output_tokens is not None:
        output = min(output, spec.max_output_tokens)
    return approx_tokens(request.prompt_chars) + output


@dataclass(slots=True)
class Bucket:
    """A continuously refilling token bucket."""

    capacity: float
    refill_per_s: float
    level: float
    updated_at: float

    @classmethod
    def per_minute(cls, limit: float, now: float) -> Bucket:
        return cls(capacity=limit, refill_per_s=limit / 60.0, level=limit, updated_at=now)

    def _refill(self, now: float) -> None:
        if now > self.updated_at:
            gained = (now - self.updated_at) * self.refill_per_s
            self.level = min(self.capacity, self.level + gained)
            self.updated_at = now

    def wait_for(self, now: float, cost: float) -> float:
        """Seconds until `cost` is available (0.0 if it already is)."""
        self._refill(now)
        # A single request larger than the whole bucket would wait forever;
        # admit it when the bucket is full rather than deadlocking.
        cost = min(cost, self.capacity)
        return 0.0 if self.level >= cost else (cost - self.level) / self.refill_per_s

    def consume(self, now: float, cost: float) -> None:
        self._refill(now)
        self.level = max(0.0, self.level - min(cost, self.capacity))

    def adjust(self, now: float, delta: float) -> None:
        """Reconcile an estimate with reality (positive delta = we under-counted)."""
        self._refill(now)
        self.level = min(self.capacity, max(0.0, self.level - delta))


class DailyCounterStore(Protocol):
    """Persistence for request-per-day counters, so a restart keeps counting."""

    async def load(self, provider: str, model: str, day: date) -> int: ...

    async def bump(self, provider: str, model: str, day: date, requests: int) -> int: ...


class InMemoryDailyCounters:
    """Default store: fine for tests and single-process dev, forgets on restart."""

    def __init__(self) -> None:
        self._counts: dict[tuple[str, str, date], int] = {}

    async def load(self, provider: str, model: str, day: date) -> int:
        return self._counts.get((provider, model, day), 0)

    async def bump(self, provider: str, model: str, day: date, requests: int) -> int:
        key = (provider, model, day)
        self._counts[key] = self._counts.get(key, 0) + requests
        return self._counts[key]


@dataclass(slots=True)
class _Waiter:
    priority: int
    sequence: int
    cost: int
    future: asyncio.Future[None]

    def __lt__(self, other: _Waiter) -> bool:
        return (self.priority, self.sequence) < (other.priority, other.sequence)


@dataclass
class ModelLimiter:
    """Admission control for one (provider, model).

    A single dispatcher task hands out grants: it repeatedly looks at the
    highest-priority waiter, sleeps until the buckets allow it, then admits it.
    Re-checking the queue head after every sleep is what makes priority
    meaningful under sustained contention.
    """

    spec: ModelSpec
    counters: DailyCounterStore
    clock: MonotonicClock = time.monotonic
    wall_clock: WallClock = _now
    sleep: Sleeper = asyncio.sleep
    _rpm: Bucket | None = field(default=None, init=False)
    _tpm: Bucket | None = field(default=None, init=False)
    _queue: list[_Waiter] = field(default_factory=list, init=False)
    _sequence: int = field(default=0, init=False)
    _dispatcher: asyncio.Task[None] | None = field(default=None, init=False)
    _day: date | None = field(default=None, init=False)
    _requests_today: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        now = self.clock()
        if self.spec.rpm:
            self._rpm = Bucket.per_minute(self.spec.rpm, now)
        if self.spec.tpm:
            self._tpm = Bucket.per_minute(self.spec.tpm, now)

    @property
    def today(self) -> date:
        return self.wall_clock(ZoneInfo(self.spec.rpd_reset_tz)).date()

    async def _sync_day(self) -> None:
        """Load the persisted count on first use and after the reset boundary."""
        today = self.today
        if self._day != today:
            self._day = today
            self._requests_today = await self.counters.load(
                self.spec.provider, self.spec.name, today
            )

    async def remaining_today(self) -> int | None:
        if not self.spec.rpd:
            return None
        await self._sync_day()
        return max(0, self.spec.rpd - self._requests_today)

    async def acquire(self, *, priority: int, cost: int) -> None:
        """Wait until this model may be called, or raise if the day's quota is gone."""
        await self._sync_day()
        if self.spec.rpd and self._requests_today >= self.spec.rpd:
            raise DailyQuotaExhaustedError(
                f"{self.spec.name} has used its {self.spec.rpd} requests for "
                f"{self._day} ({self.spec.rpd_reset_tz}).",
                provider=self.spec.provider,
                model=self.spec.name,
            )

        if self._rpm or self._tpm:
            await self._wait_in_queue(priority=priority, cost=cost)

        self._requests_today = await self.counters.bump(
            self.spec.provider, self.spec.name, self._day or self.today, 1
        )

    async def _wait_in_queue(self, *, priority: int, cost: int) -> None:
        self._sequence += 1
        waiter = _Waiter(priority, self._sequence, cost, asyncio.get_running_loop().create_future())
        heapq.heappush(self._queue, waiter)
        if self._dispatcher is None or self._dispatcher.done():
            self._dispatcher = asyncio.create_task(self._dispatch())
        try:
            await waiter.future
        except asyncio.CancelledError:
            waiter.future.cancel()
            raise

    async def _dispatch(self) -> None:
        while self._queue:
            head = self._queue[0]
            if head.future.done():
                heapq.heappop(self._queue)
                continue
            now = self.clock()
            wait = max(
                self._rpm.wait_for(now, 1) if self._rpm else 0.0,
                self._tpm.wait_for(now, head.cost) if self._tpm else 0.0,
            )
            if wait > 0:
                await self.sleep(min(wait, _MAX_SLEEP_S))
                continue
            heapq.heappop(self._queue)
            if self._rpm:
                self._rpm.consume(now, 1)
            if self._tpm:
                self._tpm.consume(now, head.cost)
            head.future.set_result(None)

    def reconcile(self, *, estimated: int, actual: int) -> None:
        """Correct the TPM bucket once real usage is known."""
        if self._tpm and actual != estimated:
            self._tpm.adjust(self.clock(), actual - estimated)

    @property
    def queue_depth(self) -> int:
        return len(self._queue)


class RateLimiter:
    """One `ModelLimiter` per model, created on demand."""

    def __init__(
        self,
        *,
        counters: DailyCounterStore | None = None,
        clock: MonotonicClock = time.monotonic,
        wall_clock: WallClock = _now,
        sleep: Sleeper = asyncio.sleep,
    ) -> None:
        self._counters = counters or InMemoryDailyCounters()
        self._clock = clock
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._limiters: dict[str, ModelLimiter] = {}

    def for_spec(self, spec: ModelSpec) -> ModelLimiter:
        if spec.name not in self._limiters:
            self._limiters[spec.name] = ModelLimiter(
                spec=spec,
                counters=self._counters,
                clock=self._clock,
                wall_clock=self._wall_clock,
                sleep=self._sleep,
            )
        return self._limiters[spec.name]

    async def snapshot(self) -> dict[str, dict[str, object]]:
        """Observable state for /readyz and the Phase 1.4 ledger."""
        return {
            name: {
                "queue_depth": limiter.queue_depth,
                "remaining_today": await limiter.remaining_today(),
            }
            for name, limiter in self._limiters.items()
        }
