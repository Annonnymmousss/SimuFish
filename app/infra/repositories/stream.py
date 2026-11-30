"""Commit-ordered per-run stream journal. The caller commits and notifies afterwards."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.stream import StreamMessage, StreamRecord
from app.infra.models import RefereeRunRow, RunStreamRow


class StreamRepository:
    def __init__(self, session: AsyncSession, run_id: UUID) -> None:
        self.session, self.run_id = session, run_id

    async def exists(self) -> bool:
        return await self.session.get(RefereeRunRow, self.run_id) is not None

    async def contains(self, sequence: int) -> bool:
        return await self.session.get(RunStreamRow, (self.run_id, sequence)) is not None

    async def append(self, messages: Sequence[StreamMessage]) -> None:
        if not messages:
            return
        # All producers take this lock. A global identity alone is unsafe: a
        # later transaction could commit first and a cursor would skip the earlier one.
        run = await self.session.scalar(
            select(RefereeRunRow.run_id)
            .where(RefereeRunRow.run_id == self.run_id)
            .with_for_update()
        )
        if run is None:
            # Legacy memory-only runs have no referee lifecycle/stream.
            return
        sequence = (
            await self.session.scalar(
                select(func.coalesce(func.max(RunStreamRow.sequence), 0)).where(
                    RunStreamRow.run_id == self.run_id
                )
            )
        ) or 0
        for message in messages:
            existing = await self.session.scalar(
                select(RunStreamRow).where(
                    RunStreamRow.run_id == self.run_id, RunStreamRow.key == message.key
                )
            )
            if existing is not None:
                # Retries are immutable: never replace an already published fact.
                continue
            sequence += 1
            self.session.add(
                RunStreamRow(
                    run_id=self.run_id, sequence=sequence, **message.model_dump(mode="json")
                )
            )
            await self.session.flush()

    async def after(self, sequence: int, *, limit: int = 128) -> tuple[StreamRecord, ...]:
        rows = (
            await self.session.scalars(
                select(RunStreamRow)
                .where(RunStreamRow.run_id == self.run_id, RunStreamRow.sequence > sequence)
                .order_by(RunStreamRow.sequence)
                .limit(limit)
            )
        ).all()
        return tuple(
            StreamRecord(
                run_id=r.run_id,
                sequence=r.sequence,
                key=r.key,
                kind=r.kind,
                round_number=r.round_number,
                data=r.data,
            )
            for r in rows
        )
