"""Managed-run metadata; callers take the referee row lock before mutating it."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.halting import ExecutionRecord
from app.domain.provenance import RunConfig
from app.domain.run_control import RunOptions
from app.infra.models import ManagedRunRow, SimulationExecutionRow


class RunControlRepository:
    def __init__(self, session: AsyncSession, run_id: UUID) -> None:
        self.session, self.run_id = session, run_id

    async def get(self) -> ManagedRunRow | None:
        return await self.session.get(ManagedRunRow, self.run_id)

    async def add(self, options: RunOptions, config: RunConfig) -> None:
        self.session.add(
            ManagedRunRow(
                run_id=self.run_id,
                options=options.model_dump(mode="json"),
                config=config.model_dump(mode="json"),
                config_hash=config.config_hash,
            )
        )
        await self.session.flush()

    async def save_record(self, record: ExecutionRecord) -> None:
        row = await self.session.get(SimulationExecutionRow, self.run_id)
        if row is None or record.run_id != self.run_id:
            raise ValueError("execution must belong to this run")
        row.record = record.model_dump(mode="json")
        await self.session.flush()
