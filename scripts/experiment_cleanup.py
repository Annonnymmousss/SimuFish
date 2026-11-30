"""Remove only explicitly owned experimental groups, preserving unrelated database rows."""

from collections.abc import Sequence
from uuid import UUID

from app.infra.db import Base
from app.infra.models import RefereeRunRow, RepeatGroupRow
from app.services.repeats import RepeatService
from app.services.runs import RunService
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import delete


async def cleanup_groups(
    runs: RunService, saver: AsyncPostgresSaver, identifiers: Sequence[UUID]
) -> None:
    repeats = RepeatService(runs)
    groups = [await repeats.get(identifier) for identifier in identifiers]
    run_ids = [m.run_id for g in groups for m in g.members]
    async with runs.db.session() as session:
        for group in sorted(groups, key=lambda g: g.paired_with is None):
            await session.execute(delete(RepeatGroupRow).where(RepeatGroupRow.id == group.id))
        await session.execute(delete(RefereeRunRow).where(RefereeRunRow.run_id.in_(run_ids)))
        for table in Base.metadata.sorted_tables:
            if "run_id" in table.c and not any(
                fk.column.table.name == "referee_runs" for fk in table.foreign_keys
            ):
                await session.execute(delete(table).where(table.c.run_id.in_(run_ids)))
        await session.commit()
    for run_id in run_ids:
        await saver.adelete_thread(f"simulation:{run_id}")
