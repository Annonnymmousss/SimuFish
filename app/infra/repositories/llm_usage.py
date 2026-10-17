"""Persistent request-per-day counters for free-tier quotas.

Implements `app.llm.limits.DailyCounterStore` structurally. Each operation uses
its own short-lived session: the limiter is called outside any request scope, and
one upsert per model call is negligible next to the call itself.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.infra.db import Database
from app.infra.models import LLMDailyUsageRow


class PostgresDailyCounters:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def load(self, provider: str, model: str, day: date) -> int:
        stmt = select(LLMDailyUsageRow.request_count).where(
            LLMDailyUsageRow.provider == provider,
            LLMDailyUsageRow.model == model,
            LLMDailyUsageRow.usage_date == day,
        )
        async with self._db.session() as session:
            return int((await session.execute(stmt)).scalar_one_or_none() or 0)

    async def bump(self, provider: str, model: str, day: date, requests: int) -> int:
        """Atomic increment: concurrent workers cannot lose a count between them."""
        stmt = (
            insert(LLMDailyUsageRow)
            .values(provider=provider, model=model, usage_date=day, request_count=requests)
            .on_conflict_do_update(
                index_elements=["provider", "model", "usage_date"],
                set_={"request_count": LLMDailyUsageRow.request_count + requests},
            )
            .returning(LLMDailyUsageRow.request_count)
        )
        async with self._db.session() as session:
            count = int((await session.execute(stmt)).scalar_one())
            await session.commit()
            return count
