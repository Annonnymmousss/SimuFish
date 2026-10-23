"""World persistence. Insert-only, by design.

There is deliberately no `update` method. A world is what a run cites, so editing
one in place would retroactively change what every result that referenced it was
about; the service inserts the next version instead. The absence of the method is
the enforcement — a rule that lives only in a comment is a rule someone will
route around in a hurry.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select

from app.domain.world import World
from app.infra.models import WorldRow
from app.infra.repositories.base import SQLAlchemyRepository


def _to_domain(row: WorldRow) -> World:
    return World.model_validate(
        {
            "id": row.id,
            "scenario_id": row.scenario_id,
            "version": row.version,
            "entities": row.entities,
            "relationships": row.relationships,
            "rules": row.rules,
            "agent_profiles": row.agent_profiles,
            # Stored rows are approved rows; the flag is what a reader of the
            # domain object expects to find, so it is reconstituted here.
            "approved_by_human": True,
        }
    )


class WorldRepository(SQLAlchemyRepository):
    async def add(self, world: World, *, build_id: UUID, approved_by: str) -> World:
        row = WorldRow(
            id=world.id,
            scenario_id=world.scenario_id,
            build_id=build_id,
            version=world.version,
            entities=[entity.model_dump(mode="json") for entity in world.entities],
            relationships=[edge.model_dump(mode="json") for edge in world.relationships],
            rules=[rule.model_dump(mode="json") for rule in world.rules],
            agent_profiles=[profile.model_dump(mode="json") for profile in world.agent_profiles],
            approved_by=approved_by,
        )
        self._session.add(row)
        await self._session.flush()
        await self._session.refresh(row)
        return _to_domain(row)

    async def get(self, world_id: UUID) -> World | None:
        row = await self._session.get(WorldRow, world_id)
        return _to_domain(row) if row else None

    async def versions(self, scenario_id: UUID) -> list[World]:
        """Every version of a scenario's world, newest first."""
        stmt = (
            select(WorldRow)
            .where(WorldRow.scenario_id == scenario_id)
            .order_by(WorldRow.version.desc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_to_domain(row) for row in rows]

    async def next_version(self, scenario_id: UUID) -> int:
        """One past the highest version this scenario has.

        Two approvals racing here both compute the same number and the second
        insert violates the unique constraint, which surfaces as a 409 rather
        than as two worlds quietly sharing a version.
        """
        stmt = select(func.max(WorldRow.version)).where(WorldRow.scenario_id == scenario_id)
        highest = (await self._session.execute(stmt)).scalar_one_or_none()
        return int(highest or 0) + 1

    async def build_of(self, world_id: UUID) -> UUID | None:
        """Which build produced a world, for tracing it back to its extraction."""
        row = await self._session.get(WorldRow, world_id)
        return row.build_id if row else None
