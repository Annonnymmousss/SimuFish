"""Persistent store for recorded model responses (see `app.llm.cache`).

Implements `CacheStore` structurally. Writes are upserts, so re-recording the same
request replaces the old response rather than failing, and reads bump a hit
counter so dead fixtures are visible.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.infra.db import Database
from app.infra.models import LLMCacheRow

_PAYLOAD_COLUMNS = (
    "model",
    "provider",
    "text",
    "finish_reason",
    "truncated",
    "input_tokens",
    "output_tokens",
    "estimated_usage",
    "latency_ms",
)


class PostgresCacheStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, key: str) -> dict[str, Any] | None:
        async with self._db.session() as session:
            row = (
                await session.execute(select(LLMCacheRow).where(LLMCacheRow.key == key))
            ).scalar_one_or_none()
            if row is None:
                return None
            await session.execute(
                update(LLMCacheRow)
                .where(LLMCacheRow.key == key)
                .values(hits=LLMCacheRow.hits + 1, last_used_at=func.now())
            )
            await session.commit()
            return {
                "model": row.model,
                "provider": row.provider,
                "text": row.text,
                "finish_reason": row.finish_reason,
                "truncated": row.truncated,
                "input_tokens": row.input_tokens,
                "output_tokens": row.output_tokens,
                "estimated_usage": row.estimated_usage,
                "latency_ms": row.latency_ms,
                "request": row.request,
            }

    async def put(self, key: str, payload: dict[str, Any]) -> None:
        values = {name: payload.get(name) for name in _PAYLOAD_COLUMNS}
        values["request"] = payload.get("request")
        stmt = (
            insert(LLMCacheRow)
            .values(key=key, **values)
            .on_conflict_do_update(index_elements=["key"], set_=values)
        )
        async with self._db.session() as session:
            await session.execute(stmt)
            await session.commit()
