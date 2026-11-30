"""Atomic round snapshots and a fenced lease for post-commit memory delivery."""

from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.broadcast import BroadcastReceipt, MemoryDelivery, RoundSnapshot
from app.infra.models import SimulationRoundRow


def receipt(row: SimulationRoundRow) -> BroadcastReceipt:
    return BroadcastReceipt.model_validate(
        {
            "snapshot": row.snapshot,
            "memory_status": row.memory_status,
            "memory_result": row.memory_result,
            "error_code": row.error_code,
        }
    )


class BroadcastRepository:
    def __init__(self, session: AsyncSession, run_id: UUID) -> None:
        self.session, self.run_id = session, run_id

    async def has_rounds(self) -> bool:
        query = (
            select(SimulationRoundRow.run_id)
            .where(SimulationRoundRow.run_id == self.run_id)
            .limit(1)
        )
        return (await self.session.execute(query)).scalar_one_or_none() is not None

    async def get(self, round_number: int) -> SimulationRoundRow | None:
        return await self.session.get(SimulationRoundRow, (self.run_id, round_number))

    async def add(self, snapshot: RoundSnapshot, fingerprint: str) -> None:
        if snapshot.result.run_id != self.run_id:
            raise ValueError("snapshot belongs to another run")
        self.session.add(
            SimulationRoundRow(
                run_id=self.run_id,
                round_number=snapshot.result.round_number,
                fingerprint=fingerprint,
                snapshot=snapshot.model_dump(mode="json"),
                memory_status="pending",
            )
        )
        await self.session.flush()

    async def claim(self, round_number: int, token: UUID, seconds: int) -> bool:
        stmt = (
            update(SimulationRoundRow)
            .where(
                SimulationRoundRow.run_id == self.run_id,
                SimulationRoundRow.round_number == round_number,
                or_(
                    SimulationRoundRow.memory_status == "pending",
                    and_(
                        SimulationRoundRow.memory_status == "delivering",
                        SimulationRoundRow.lease_until <= func.now(),
                    ),
                ),
            )
            .values(
                memory_status="delivering",
                lease_token=token,
                lease_until=func.now() + timedelta(seconds=seconds),
                error_code=None,
            )
        )
        return (
            await self.session.execute(stmt.returning(SimulationRoundRow.run_id))
        ).scalar_one_or_none() is not None

    async def release(self, round_number: int, token: UUID, error_code: str) -> None:
        await self.session.execute(
            update(SimulationRoundRow)
            .where(
                SimulationRoundRow.run_id == self.run_id,
                SimulationRoundRow.round_number == round_number,
                SimulationRoundRow.memory_status == "delivering",
                SimulationRoundRow.lease_token == token,
            )
            .values(
                memory_status="pending",
                lease_token=None,
                lease_until=None,
                error_code=error_code[:100],
            )
        )

    async def complete(
        self, round_number: int, token: UUID, snapshot: RoundSnapshot, result: MemoryDelivery
    ) -> bool:
        if (snapshot.result.run_id, snapshot.result.round_number) != (self.run_id, round_number):
            raise ValueError("completion snapshot belongs to another run or round")
        stmt = (
            update(SimulationRoundRow)
            .where(
                SimulationRoundRow.run_id == self.run_id,
                SimulationRoundRow.round_number == round_number,
                SimulationRoundRow.memory_status == "delivering",
                SimulationRoundRow.lease_token == token,
            )
            .values(
                memory_status="complete",
                lease_token=None,
                lease_until=None,
                error_code=None,
                snapshot=snapshot.model_dump(mode="json"),
                memory_result=result.model_dump(mode="json"),
            )
        )
        return (
            await self.session.execute(stmt.returning(SimulationRoundRow.run_id))
        ).scalar_one_or_none() is not None

    async def recover_owned_delivery(self, round_number: int) -> None:
        """Only after acquiring exclusive managed-worker ownership after a crash."""
        from app.infra.run_lock import owns_run

        if not owns_run(self.run_id):
            raise ValueError("delivery recovery requires exclusive run ownership")
        await self.session.execute(
            update(SimulationRoundRow)
            .where(
                SimulationRoundRow.run_id == self.run_id,
                SimulationRoundRow.round_number == round_number,
                SimulationRoundRow.memory_status == "delivering",
            )
            .values(
                memory_status="pending",
                lease_token=None,
                lease_until=None,
                error_code="WorkerRecovered",
            )
        )
