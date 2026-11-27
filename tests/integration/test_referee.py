"""Actual Postgres locks, conservation, durable replay, and rollback after writes."""

import asyncio
from decimal import Decimal
from uuid import UUID

import pytest
from app.core.config import Settings
from app.domain.referee import RoundRequest, initial_state
from app.infra.db import Database
from app.infra.models import RefereeBalanceRow, RefereeEntryRow, RefereeRoundRow
from app.infra.repositories.referee import RefereeRepository
from app.services.referee import RefereeService, RoundConflict
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError

from tests.unit.test_referee import RUN_ID, buy, config, invest, request


async def test_real_trade_restart_replay_and_resource_ledger(database: Settings) -> None:
    db = Database(database.database_url)
    try:
        service = RefereeService(db)
        await service.initialize(config())
        actions = request(("buyer_a", buy()), ("investor", invest()))
        result = await service.resolve(actions)
        assert all(r.accepted for r in result.resolutions)
        assert result.state.balances["buyer_a"]["budget"] == 90
        assert result.state.balances["seller"]["budget"] == 120
        await db.dispose()
        # A new connection pool/service is a real restart of the persistence boundary.
        service = RefereeService(db)
        replay = await service.resolve(
            actions.model_copy(update={"actions": tuple(reversed(actions.actions))})
        )
        assert replay == result
        assert (await service.state(RUN_ID)) == result.state
        context, _checker = await service.admission(RUN_ID, "buyer_a")
        assert context.round_number == 2 and context.resources["budget"] == 90
        assert context.prices["Product"] == 10
        async with db.session() as session:
            assert await session.scalar(select(func.count()).select_from(RefereeRoundRow)) == 1
            entries = (
                (
                    await session.execute(
                        select(RefereeEntryRow).where(RefereeEntryRow.run_id == RUN_ID)
                    )
                )
                .scalars()
                .all()
            )
            assert len(entries) == sum(len(r.entries) for r in result.resolutions)
            assert all(e.delta == e.after - e.before for e in entries)
    finally:
        await db.dispose()


async def test_concurrent_replay_charges_exactly_once(database: Settings) -> None:
    db = Database(database.database_url, pool_size=5)
    try:
        setup = config().model_copy(update={"holdings": {"seller": {"Product": 1}}})
        service = RefereeService(db)
        await service.initialize(setup)
        actions = request(("buyer_a", buy()), ("buyer_b", buy()))
        results = await asyncio.gather(*(service.resolve(actions) for _ in range(5)))
        assert all(item == results[0] for item in results)
        assert sum(r.accepted for r in results[0].resolutions) == 1
        state = await service.state(RUN_ID)
        assert sum(b["inventory"] for b in state.balances.values()) == 1
        assert sum(b["budget"] for b in state.balances.values()) == 800
        assert state.balances["seller"]["budget"] == 110
        async with db.session() as session:
            assert await session.scalar(select(func.count()).select_from(RefereeRoundRow)) == 1
    finally:
        await db.dispose()


async def test_different_requests_cannot_overwrite_a_committed_round(database: Settings) -> None:
    db = Database(database.database_url)
    try:
        service = RefereeService(db)
        await service.initialize(config())
        results = await asyncio.gather(
            service.resolve(request(("buyer_a", buy()))),
            service.resolve(request(("buyer_b", buy()))),
            return_exceptions=True,
        )
        assert sum(isinstance(item, RoundConflict) for item in results) == 1
        assert (await service.state(RUN_ID)).balances["seller"]["budget"] == 110
    finally:
        await db.dispose()


async def test_error_after_writes_rolls_back_balances_state_receipt_and_audit(
    database: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(database.database_url)
    try:
        service = RefereeService(db)
        original = await service.initialize(config())
        save = RefereeRepository.save

        async def fail_after_writing(self, result):
            await save(self, result)
            raise RuntimeError("simulated crash before commit")

        monkeypatch.setattr(RefereeRepository, "save", fail_after_writing)
        with pytest.raises(RuntimeError, match="simulated crash"):
            await service.resolve(request(("buyer_a", buy())))
        assert await service.state(RUN_ID) == original
        async with db.session() as session:
            assert await session.scalar(select(func.count()).select_from(RefereeRoundRow)) == 0
            assert await session.scalar(select(func.count()).select_from(RefereeEntryRow)) == 0
        monkeypatch.setattr(RefereeRepository, "save", save)
        assert (await service.resolve(request(("buyer_a", buy())))).resolutions[0].accepted
    finally:
        await db.dispose()


async def test_runs_and_immutable_configs_are_scoped(database: Settings) -> None:
    db = Database(database.database_url)
    try:
        service = RefereeService(db)
        setup = config()
        await service.initialize(setup)
        other = setup.model_copy(update={"run_id": UUID(int=999)})
        await service.initialize(other)
        await service.resolve(request(("buyer_a", buy())))
        assert await service.state(other.run_id) == initial_state(other)
        with pytest.raises(ValueError, match="immutable"):
            await service.initialize(setup.model_copy(update={"seed": 100}))
        assert (await service.initialize(setup)).round_number == 1
        with pytest.raises(ValueError, match="does not exist"):
            await service.state(UUID(int=1))
        with pytest.raises(ValueError, match="contiguous"):
            await service.resolve(RoundRequest(run_id=RUN_ID, round_number=3, actions=()))
    finally:
        await db.dispose()


@pytest.mark.parametrize(
    "resource,value",
    [
        ("budget", Decimal("-0.01")),
        ("budget", Decimal("NaN")),
        ("budget", Decimal("Infinity")),
        ("credibility", Decimal("1.01")),
        ("inventory", Decimal("0.5")),
        ("headcount", Decimal("0.5")),
    ],
)
async def test_sql_cannot_store_invalid_resource_balances(
    database: Settings, resource: str, value: Decimal
) -> None:
    db = Database(database.database_url)
    try:
        service = RefereeService(db)
        original = await service.initialize(config())
        with pytest.raises(DBAPIError) as error:
            async with db.session() as session:
                await session.execute(
                    update(RefereeBalanceRow)
                    .where(
                        RefereeBalanceRow.run_id == RUN_ID,
                        RefereeBalanceRow.agent_id == "buyer_a",
                        RefereeBalanceRow.resource == resource,
                    )
                    .values(amount=value)
                )
                await session.commit()
        assert getattr(error.value.orig, "sqlstate", None) in {"23514", "22003"}
        assert await service.state(RUN_ID) == original
    finally:
        await db.dispose()


async def test_stale_admission_is_rechecked_against_committed_prices(database: Settings) -> None:
    from app.domain.actions import EntityTarget, PriceChange

    db = Database(database.database_url)
    try:
        service = RefereeService(db)
        await service.initialize(config())
        old, _ = await service.admission(RUN_ID, "buyer_a")
        assert old.prices["Product"] == 10
        change = PriceChange(reason="Requote", target=EntityTarget(id="Product"), new_price="101")
        await service.resolve(request(("seller", change)))
        result = await service.resolve(request(("buyer_a", buy()), round_number=2))
        assert result.resolutions[0].event.payload["code"] == "unaffordable"
        assert result.state.balances["buyer_a"]["budget"] == 100
        assert result.state.holdings["seller"]["Product"] == 2
    finally:
        await db.dispose()
