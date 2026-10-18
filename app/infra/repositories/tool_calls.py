"""Persistent tool-call log (see `app.agents.tools`).

Implements `ToolCallLog` structurally. Only calls made inside a run are stored —
they are the only ones a crash can replay.

Two write paths, deliberately different:

* `record_in` is used by mutating tools and writes **in the caller's
  transaction**, so the write and its idempotency record commit together. It lets
  a duplicate-key violation propagate, because that conflict is how a concurrent
  duplicate learns to roll its own write back.
* `record` is used for the read-only audit trail, commits on its own, and
  tolerates a conflict: losing an audit row is not worth failing a call over.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.tools import ToolCallKey, ToolResult
from app.infra.db import Database
from app.infra.models import ToolCallRow


def _filters(key: ToolCallKey) -> list[ColumnElement[bool]]:
    return [
        ToolCallRow.run_id == key.run_id,
        ToolCallRow.round == (key.round or 0),
        ToolCallRow.agent_id == (key.agent_id or ""),
        ToolCallRow.tool == key.tool,
        ToolCallRow.args_hash == key.args_hash,
    ]


def _values(key: ToolCallKey, result: ToolResult, *, store_data: bool) -> dict[str, object]:
    return {
        "run_id": key.run_id,
        "round": key.round or 0,
        "agent_id": key.agent_id or "",
        "tool": key.tool,
        "args_hash": key.args_hash,
        "ok": result.ok,
        "error_code": result.error_code,
        # The whole envelope, so a replay reproduces exactly what the first call
        # returned rather than a lossy approximation of it.
        "message": result.message,
        "retryable": result.retryable,
        "data": dict(result.data) if (store_data and result.data) else None,
    }


class PostgresToolCallLog:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, key: ToolCallKey) -> ToolResult | None:
        if not key.replayable:
            return None
        async with self._db.session() as session:
            row = (
                await session.execute(select(ToolCallRow).where(*_filters(key)))
            ).scalar_one_or_none()
        if row is None:
            return None
        return ToolResult(
            ok=row.ok,
            data=row.data,
            error_code=row.error_code,
            retryable=row.retryable,
            message=row.message,
        )

    async def record(self, key: ToolCallKey, result: ToolResult, *, store_data: bool) -> None:
        if not key.replayable:
            return
        stmt = (
            insert(ToolCallRow)
            .values(**_values(key, result, store_data=store_data))
            .on_conflict_do_nothing(constraint="uq_tool_calls_identity")
        )
        async with self._db.session() as session:
            await session.execute(stmt)
            await session.commit()

    async def record_in(self, session: AsyncSession, key: ToolCallKey, result: ToolResult) -> None:
        """Record inside the caller's transaction. Raises on a duplicate key."""
        if not key.replayable:
            return
        await session.execute(insert(ToolCallRow).values(**_values(key, result, store_data=True)))

    async def record_in_own_transaction(self, key: ToolCallKey, result: ToolResult) -> None:
        """A committed mutating record, as `record_in` would leave it. Raises on conflict."""
        async with self._db.session() as session:
            await self.record_in(session, key, result)
            await session.commit()
