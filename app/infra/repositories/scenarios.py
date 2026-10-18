"""Scenario persistence. Accepts and returns domain objects only."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select

from app.domain.scenario import Scenario, ScenarioDraft
from app.infra.models import ScenarioRow
from app.infra.repositories.base import SQLAlchemyRepository


def _to_domain(row: ScenarioRow) -> Scenario:
    return Scenario(
        id=row.id,
        title=row.title,
        prompt=row.prompt,
        seed_docs=tuple(row.seed_docs),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class ScenarioRepository(SQLAlchemyRepository):
    async def add(self, draft: ScenarioDraft) -> Scenario:
        row = ScenarioRow(title=draft.title, prompt=draft.prompt, seed_docs=list(draft.seed_docs))
        self._session.add(row)
        await self._session.flush()
        await self._session.refresh(row)
        return _to_domain(row)

    async def get(self, scenario_id: UUID) -> Scenario | None:
        row = await self._session.get(ScenarioRow, scenario_id)
        return _to_domain(row) if row else None

    async def list_page(self, *, limit: int, offset: int) -> list[Scenario]:
        stmt = (
            select(ScenarioRow)
            .order_by(ScenarioRow.created_at.desc(), ScenarioRow.id)
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_to_domain(row) for row in rows]

    async def search(self, query: str, *, limit: int) -> list[Scenario]:
        """Case-insensitive substring match over title and prompt, newest first."""
        pattern = f"%{query.strip()}%"
        stmt = (
            select(ScenarioRow)
            .where(or_(ScenarioRow.title.ilike(pattern), ScenarioRow.prompt.ilike(pattern)))
            .order_by(ScenarioRow.created_at.desc(), ScenarioRow.id)
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_to_domain(row) for row in rows]

    async def count(self) -> int:
        stmt = select(func.count()).select_from(ScenarioRow)
        return int((await self._session.execute(stmt)).scalar_one())

    async def update(self, scenario_id: UUID, changes: Mapping[str, Any]) -> Scenario | None:
        row = await self._session.get(ScenarioRow, scenario_id)
        if row is None:
            return None
        for field, value in changes.items():
            setattr(row, field, list(value) if field == "seed_docs" else value)
        await self._session.flush()
        await self._session.refresh(row)
        return _to_domain(row)

    async def delete(self, scenario_id: UUID) -> bool:
        row = await self._session.get(ScenarioRow, scenario_id)
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.flush()
        return True
