"""Repeat-group plans are committed alongside every member registration."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.experiments import RepeatGroup
from app.infra.models import RepeatGroupRow


class RepeatRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, identifier: UUID) -> RepeatGroup | None:
        row = await self.session.get(RepeatGroupRow, identifier)
        return RepeatGroup.model_validate(row.plan) if row else None

    async def add(self, group: RepeatGroup) -> None:
        self.session.add(
            RepeatGroupRow(
                id=group.id, paired_with=group.paired_with, plan=group.model_dump(mode="json")
            )
        )
        await self.session.flush()
