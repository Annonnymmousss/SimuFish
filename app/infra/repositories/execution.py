"""Compact executor outcome; report traces reuse the authoritative round receipts."""

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.broadcast import BroadcastReceipt
from app.domain.halting import ExecutionRecord
from app.infra.models import SimulationExecutionRow, SimulationRoundRow
from app.infra.repositories.broadcast import receipt


class ExecutionRepository:
    def __init__(self, session: AsyncSession, run_id: UUID) -> None:
        self.session, self.run_id = session, run_id

    async def get(self) -> ExecutionRecord | None:
        row = await self.session.get(SimulationExecutionRow, self.run_id)
        return ExecutionRecord.model_validate(row.record) if row else None

    async def start(self, record: ExecutionRecord) -> bool:
        inserted = await self.session.execute(
            insert(SimulationExecutionRow)
            .values(run_id=self.run_id, record=record.model_dump(mode="json"))
            .on_conflict_do_nothing()
            .returning(SimulationExecutionRow.run_id)
        )
        return inserted.scalar_one_or_none() is not None

    async def finish(self, record: ExecutionRecord) -> None:
        if record.run_id != self.run_id or record.status == "running":
            raise ValueError("finish requires this run's stopped execution")
        await self.session.execute(
            update(SimulationExecutionRow)
            .where(SimulationExecutionRow.run_id == self.run_id)
            .values(record=record.model_dump(mode="json"))
        )

    async def trace(self) -> tuple[BroadcastReceipt, ...]:
        rows = (
            (
                await self.session.execute(
                    select(SimulationRoundRow)
                    .where(SimulationRoundRow.run_id == self.run_id)
                    .order_by(SimulationRoundRow.round_number)
                )
            )
            .scalars()
            .all()
        )
        return tuple(receipt(row) for row in rows)

    async def recent(self, limit: int) -> tuple[BroadcastReceipt, ...]:
        """The last `limit` rounds, oldest first.

        Each round's graph nodes need the previous snapshot or three, not the
        whole trace. Loading (and validating) every past round in every node
        made round N cost O(N): a 60-round run's last rounds were ~2x its first.
        """
        rows = (
            (
                await self.session.execute(
                    select(SimulationRoundRow)
                    .where(SimulationRoundRow.run_id == self.run_id)
                    .order_by(SimulationRoundRow.round_number.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return tuple(receipt(row) for row in reversed(rows))
