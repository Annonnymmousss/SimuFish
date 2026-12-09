"""Storage for atomic rounds. The caller owns the transaction and the run lock."""

from __future__ import annotations

from decimal import Decimal
from typing import cast
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.referee import RefereeConfig, RefereeState, RoundResult, canonical, initial_state
from app.domain.world import Resource
from app.infra.models import RefereeBalanceRow, RefereeEntryRow, RefereeRoundRow, RefereeRunRow


class RefereeRepository:
    def __init__(self, session: AsyncSession, run_id: UUID) -> None:
        self.session, self.run_id = session, run_id

    async def initialize(self, config: RefereeConfig) -> None:
        state = initial_state(config)
        inserted = (
            await self.session.execute(
                insert(RefereeRunRow)
                .values(
                    run_id=self.run_id,
                    config=config.model_dump(mode="json"),
                    state=state.model_dump(mode="json", exclude={"balances"}),
                )
                .on_conflict_do_nothing()
                .returning(RefereeRunRow.run_id)
            )
        ).scalar_one_or_none()
        if inserted is None:
            stored, _ = await self.load(lock=True)
            if canonical(stored) != canonical(config):
                raise ValueError("referee run configuration is immutable")
            return
        for actor, balances in state.balances.items():
            self.session.add_all(
                RefereeBalanceRow(
                    run_id=self.run_id, agent_id=actor, resource=resource, amount=amount
                )
                for resource, amount in balances.items()
            )
        await self.session.flush()

    async def load(self, *, lock: bool = False) -> tuple[RefereeConfig, RefereeState]:
        query = select(RefereeRunRow).where(RefereeRunRow.run_id == self.run_id)
        if lock:
            query = query.with_for_update()
        row = (await self.session.execute(query)).scalar_one_or_none()
        if row is None:
            raise ValueError("referee run does not exist")
        rows = (
            (
                await self.session.execute(
                    select(RefereeBalanceRow).where(RefereeBalanceRow.run_id == self.run_id)
                )
            )
            .scalars()
            .all()
        )
        balances: dict[str, dict[Resource, Decimal]] = {}
        for balance in rows:
            balances.setdefault(balance.agent_id, {})[cast(Resource, balance.resource)] = (
                balance.amount
            )
        return RefereeConfig.model_validate(row.config), RefereeState.model_validate(
            {**row.state, "balances": balances}
        )

    async def receipt(self, round_number: int) -> RoundResult | None:
        row = await self.session.get(RefereeRoundRow, (self.run_id, round_number))
        return RoundResult.model_validate(row.result) if row is not None else None

    async def save(self, result: RoundResult) -> None:
        if result.run_id != self.run_id:
            raise ValueError("receipt belongs to another run")
        self.session.add(
            RefereeRoundRow(
                run_id=self.run_id,
                round_number=result.round_number,
                fingerprint=result.fingerprint,
                result=result.model_dump(mode="json"),
            )
        )
        await self.session.flush()
        # ORM bulk UPDATE by primary key: one executemany, not one round trip per
        # (agent, resource). Eight agents with five resources made this forty
        # statements every round.
        await self.session.execute(
            update(RefereeBalanceRow),
            [
                {"run_id": self.run_id, "agent_id": actor, "resource": resource, "amount": amount}
                for actor, held in result.state.balances.items()
                for resource, amount in held.items()
            ],
        )
        await self.session.execute(
            update(RefereeRunRow)
            .where(RefereeRunRow.run_id == self.run_id)
            .values(state=result.state.model_dump(mode="json", exclude={"balances"}))
        )
        sequence = 0
        for resolution in result.resolutions:
            for entry in resolution.entries:
                self.session.add(
                    RefereeEntryRow(
                        run_id=self.run_id,
                        round_number=result.round_number,
                        sequence=sequence,
                        **entry.model_dump(),
                    )
                )
                sequence += 1
        await self.session.flush()
