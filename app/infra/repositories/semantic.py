"""Separate world namespace; ordinary per-run queries cannot see this table."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.semantic import SemanticBatch, SemanticFact
from app.infra.models import WorldSemanticMemoryRow
from app.infra.repositories.base import SQLAlchemyRepository


def to_batch(row: WorldSemanticMemoryRow) -> SemanticBatch:
    return SemanticBatch(
        id=row.id,
        world_id=row.world_id,
        source_run_id=row.source_run_id,
        agent_id=row.agent_id,
        final_round=row.final_round,
        facts=tuple(SemanticFact.model_validate(fact) for fact in row.facts),
    )


class WorldSemanticRepository(SQLAlchemyRepository):
    def __init__(self, session: AsyncSession, *, world_id: UUID, agent_id: str) -> None:
        super().__init__(session)
        self._world_id = world_id
        self._agent_id = agent_id

    async def from_run(self, run_id: UUID) -> SemanticBatch | None:
        row = (
            await self._session.execute(
                select(WorldSemanticMemoryRow).where(
                    WorldSemanticMemoryRow.world_id == self._world_id,
                    WorldSemanticMemoryRow.agent_id == self._agent_id,
                    WorldSemanticMemoryRow.source_run_id == run_id,
                )
            )
        ).scalar_one_or_none()
        return to_batch(row) if row else None

    async def recent(self, *, excluding_run: UUID, limit: int = 4) -> list[SemanticBatch]:
        rows = (
            (
                await self._session.execute(
                    select(WorldSemanticMemoryRow)
                    .where(
                        WorldSemanticMemoryRow.world_id == self._world_id,
                        WorldSemanticMemoryRow.agent_id == self._agent_id,
                        WorldSemanticMemoryRow.source_run_id != excluding_run,
                        func.jsonb_array_length(WorldSemanticMemoryRow.facts) > 0,
                    )
                    .order_by(WorldSemanticMemoryRow.created_at.desc(), WorldSemanticMemoryRow.id)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [to_batch(row) for row in rows]

    async def add(self, batch: SemanticBatch) -> bool:
        if batch.world_id != self._world_id or batch.agent_id != self._agent_id:
            raise ValueError("semantic batch belongs to another world or agent")
        statement = (
            insert(WorldSemanticMemoryRow)
            .values(
                id=batch.id,
                world_id=batch.world_id,
                source_run_id=batch.source_run_id,
                agent_id=batch.agent_id,
                final_round=batch.final_round,
                facts=[fact.model_dump(mode="json") for fact in batch.facts],
            )
            .on_conflict_do_nothing(constraint="uq_semantic_batch")
            .returning(WorldSemanticMemoryRow.id)
        )
        return (await self._session.execute(statement)).scalar_one_or_none() is not None
