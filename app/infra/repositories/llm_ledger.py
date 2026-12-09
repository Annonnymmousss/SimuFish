"""Persistent token ledger (see `app.llm.ledger`).

Implements `LedgerSink` structurally. The per-run billable total is computed by
the database rather than in Python, so a restarted process picks up a run's spend
exactly where it left off.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import case, func, select

from app.domain.broadcast import TokenUsage
from app.domain.cost import LedgerEntry
from app.infra.db import Database
from app.infra.models import TokenLedgerRow


def _to_entry(row: TokenLedgerRow) -> LedgerEntry:
    return LedgerEntry(
        task=row.task,
        model=row.model,
        provider=row.provider,
        outcome=row.outcome,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        latency_ms=row.latency_ms,
        cache_hit=row.cache_hit,
        attempts=row.attempts,
        failed_over=row.failed_over,
        cost_usd=row.cost_usd,
        estimated_usage=row.estimated_usage,
        prompt_version=row.prompt_version,
        structured_attempt=row.structured_attempt,
        run_id=row.run_id,
        agent_id=row.agent_id,
    )


class PostgresLedger:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def record(self, entry: LedgerEntry) -> None:
        row = TokenLedgerRow(
            run_id=entry.run_id,
            agent_id=entry.agent_id,
            task=entry.task,
            model=entry.model,
            provider=entry.provider,
            outcome=entry.outcome,
            input_tokens=entry.input_tokens,
            output_tokens=entry.output_tokens,
            latency_ms=entry.latency_ms,
            cache_hit=entry.cache_hit,
            attempts=entry.attempts,
            failed_over=entry.failed_over,
            cost_usd=entry.cost_usd,
            estimated_usage=entry.estimated_usage,
            prompt_version=entry.prompt_version,
            structured_attempt=entry.structured_attempt,
        )
        async with self._db.session() as session:
            session.add(row)
            await session.commit()

    async def entries_for_run(self, run_id: UUID) -> Sequence[LedgerEntry]:
        stmt = (
            select(TokenLedgerRow)
            .where(TokenLedgerRow.run_id == run_id)
            .order_by(TokenLedgerRow.created_at)
        )
        async with self._db.session() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_entry(row) for row in rows]

    async def billable_tokens_for_run(self, run_id: UUID) -> int:
        """Summed in the database: a restart must not lose a run's spend."""
        billable = case(
            (TokenLedgerRow.cache_hit.is_(True), 0),
            else_=TokenLedgerRow.input_tokens + TokenLedgerRow.output_tokens,
        )
        stmt = select(func.coalesce(func.sum(billable), 0)).where(TokenLedgerRow.run_id == run_id)
        async with self._db.session() as session:
            return int((await session.execute(stmt)).scalar_one())

    async def usage_for_run(self, run_id: UUID) -> TokenUsage:
        """`TokenUsage.of(entries_for_run(...))`, summed in the database.

        Broadcast reads this twice a round. Loading every entry made each round
        cost more than the last: a run's ledger grows by a dozen rows a round.
        """
        billable = case(
            (TokenLedgerRow.cache_hit.is_(True), 0),
            else_=TokenLedgerRow.input_tokens + TokenLedgerRow.output_tokens,
        )
        stmt = select(
            func.count(),
            func.coalesce(func.sum(TokenLedgerRow.input_tokens), 0),
            func.coalesce(func.sum(TokenLedgerRow.output_tokens), 0),
            func.coalesce(func.sum(billable), 0),
            func.count().filter(TokenLedgerRow.cache_hit.is_(True)),
            func.count().filter(TokenLedgerRow.estimated_usage.is_(True)),
        ).where(TokenLedgerRow.run_id == run_id)
        async with self._db.session() as session:
            calls, inputs, outputs, billed, hits, estimated = (await session.execute(stmt)).one()
        return TokenUsage(
            calls=calls,
            input_tokens=int(inputs),
            output_tokens=int(outputs),
            billable_tokens=int(billed),
            cache_hits=hits,
            estimated_calls=estimated,
        )
