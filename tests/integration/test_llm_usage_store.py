"""The persisted daily counter — the part that must survive a process restart."""

from __future__ import annotations

from datetime import date

import pytest
from app.core.config import Settings
from app.infra.db import Database
from app.infra.repositories.llm_usage import PostgresDailyCounters
from app.llm.limits import ModelLimiter
from app.llm.registry import MODEL_SPECS

pytestmark = pytest.mark.integration

TODAY = date(2026, 10, 17)
SPEC = MODEL_SPECS["gemini-3.8-flash"]
RPD = SPEC.rpd or 0


@pytest.fixture
async def counters(database: Settings):
    db = Database(database.database_url, pool_size=2, max_overflow=0)
    try:
        yield PostgresDailyCounters(db)
    finally:
        await db.dispose()


async def test_bump_is_atomic_and_returns_the_running_total(
    counters: PostgresDailyCounters,
) -> None:
    assert await counters.load("google", SPEC.name, TODAY) == 0
    assert await counters.bump("google", SPEC.name, TODAY, 1) == 1
    assert await counters.bump("google", SPEC.name, TODAY, 2) == 3
    assert await counters.load("google", SPEC.name, TODAY) == 3


async def test_counts_are_scoped_per_model_and_per_day(
    counters: PostgresDailyCounters,
) -> None:
    await counters.bump("google", SPEC.name, TODAY, 5)
    assert await counters.load("google", "gemini-3.5-flash-lite", TODAY) == 0
    assert await counters.load("google", SPEC.name, date(2026, 10, 18)) == 0


async def test_a_restart_keeps_the_days_quota_spent(counters: PostgresDailyCounters) -> None:
    """A fresh process must not hand itself an allowance the provider already spent."""
    limiter = ModelLimiter(spec=SPEC, counters=counters)
    for _ in range(3):
        await limiter.acquire(priority=10, cost=100)
    assert await limiter.remaining_today() == RPD - 3

    restarted = ModelLimiter(spec=SPEC, counters=counters)
    assert await restarted.remaining_today() == RPD - 3
