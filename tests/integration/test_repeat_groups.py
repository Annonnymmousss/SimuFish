"""Durable paired conditions and aggregation over real managed-run receipts."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from app.agents.graph.checkpointer import checkpointer
from app.api.exception_handlers import register_exception_handlers
from app.api.v1.runs import router
from app.core.errors import ConflictError
from app.domain.halting import HaltingConfig
from app.domain.run_control import RunOptions
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.infra.models import ManagedRunRow, RefereeRunRow, RepeatGroupRow
from app.services.repeats import RepeatService
from fastapi import FastAPI
from sqlalchemy import func, select

from tests.integration.test_broadcast import pipeline_for
from tests.integration.test_execution import Turns
from tests.integration.test_run_controls import add_world, manager
from tests.unit.test_referee import config


@pytest.fixture
async def env(database):
    db = Database(database.database_url)
    pipeline, models = pipeline_for(db)
    bus = RunEventBus()
    async with checkpointer(database) as saver:
        try:
            yield db, pipeline, models, bus, saver
        finally:
            bus.close()
            await db.dispose()


async def create(repeats, *, parent=None, rounds=2, count=3, paths=(), options=None):
    return await repeats.create(
        config(),
        options=options or RunOptions(),
        halting=HaltingConfig(max_rounds=rounds, convergence=False),
        paired_with=parent,
        repeats=count,
        declared_paths=paths,
    )


async def execute(service, group):
    for member in group.members:
        await service.work(member.run_id)


async def test_three_repeat_aa_baseline_survives_service_reload_and_publishes_bands(env):
    service = manager(env)
    repeats = RepeatService(service)
    a = await create(repeats)
    b = await create(repeats, parent=a.id)
    assert b.kind == "baseline"
    assert [m.seed for m in a.members] == [m.seed for m in b.members]
    assert len({m.run_id for m in (*a.members, *b.members)}) == 6
    assert len({m.seed for m in a.members}) == 3
    assert [m.config_hash for m in a.members] == [m.config_hash for m in b.members]
    await execute(service, a)
    await execute(service, b)
    report = await RepeatService(manager(env)).results(b.id)
    assert report.complete and report.comparison_ready and not report.issues
    assert report.execution_modes == ("live",)
    assert len(report.series) == 2 and report.noise_bands
    assert all(
        point.lower == point.upper == 0 and point.samples == 3 for point in report.noise_bands
    )
    assert report.series[0].metrics["metric:round_actions"].mean == 4
    assert report.series[0].metrics["metric:round_actions"].sample_stddev == 0
    assert "micro-to-macro" in report.caveat


async def test_intervention_requires_exact_declaration_and_refusal_is_atomic(env):
    service = manager(env)
    repeats = RepeatService(service)
    a = await create(repeats)
    for paths in [(), ("/halting",), ("/halting/max_rounds", "/seed")]:
        with pytest.raises(ConflictError):
            await create(repeats, parent=a.id, rounds=3, paths=paths)
    for table, expected in [(RepeatGroupRow, 1), (ManagedRunRow, 3), (RefereeRunRow, 3)]:
        async with env[0].session() as session:
            assert await session.scalar(select(func.count()).select_from(table)) == expected
    b = await create(repeats, parent=a.id, rounds=3, paths=("/halting/max_rounds",))
    assert b.kind == "intervention"
    with pytest.raises(ConflictError, match="repeat count"):
        await create(repeats, parent=a.id, count=2)


async def test_partial_and_failed_runs_are_visible_without_a_trusted_noise_band(env):
    service = manager(env, Turns(failures=1))
    repeats = RepeatService(service)
    a = await create(repeats)
    b = await create(repeats, parent=a.id)
    await service.work(a.members[0].run_id)
    report = await repeats.results(b.id)
    assert not report.complete and not report.comparison_ready and not report.noise_bands
    assert report.issues and not report.series
    assert len(report.statuses) == 3
    partial = await repeats.results(a.id)
    assert partial.series[0].metrics["failed"].samples == 1
    assert partial.series[0].metrics["failed"].expected == 3


async def test_invalid_late_member_rolls_back_every_registration(env, monkeypatch):
    service = manager(env)
    repeats = RepeatService(service)
    original = service.register
    count = 0

    async def failing(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 3:
            raise ValueError("injected registration failure")
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "register", failing)
    with pytest.raises(ValueError, match="injected"):
        await create(repeats)
    async with env[0].session() as session:
        assert await session.scalar(select(func.count()).select_from(ManagedRunRow)) == 0
        assert await session.scalar(select(func.count()).select_from(RefereeRunRow)) == 0
        assert await session.scalar(select(func.count()).select_from(RepeatGroupRow)) == 0


async def test_api_defaults_to_three_repeats_and_allows_a_paired_aa_condition(env):
    service = manager(env)
    world = await add_world(env[0])
    app = FastAPI()
    app.state.db, app.state.runs = env[0], service
    app.include_router(router, prefix="/api/v1")
    register_exception_handlers(app)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            a = await client.post("/api/v1/runs", json={"world_id": str(world.id), "rounds": 1})
            assert a.status_code == 201
            assert len(a.json()["run_ids"]) == 3
            group_id = a.json()["repeat_group_id"]
            b = await client.post(
                "/api/v1/runs",
                json={"world_id": str(world.id), "rounds": 1, "paired_with": group_id},
            )
            assert b.status_code == 201
            async with asyncio.timeout(10):
                while service._tasks:
                    await asyncio.gather(*list(service._tasks.values()))
                    await asyncio.sleep(0)
            result = await client.get(f"/api/v1/runs/repeats/{b.json()['repeat_group_id']}")
            assert result.status_code == 200
            assert result.json()["comparison_ready"]
            assert result.json()["noise_bands"]
            assert (await client.get(f"/api/v1/runs/repeats/{uuid4()}")).status_code == 404
            for n in [0, 11, True]:
                assert (
                    await client.post(
                        "/api/v1/runs", json={"world_id": str(world.id), "repeats": n}
                    )
                ).status_code == 422
    finally:
        await service.close()


async def test_actual_persona_requests_have_paired_seeds_across_distinct_run_ids(env):
    from app.agents.personas import RouterPolicy
    from app.llm.budget import current_context
    from app.services.deliberation import DeliberationService
    from app.services.personas import ScopedPersonaMemory
    from langchain_core.messages import AIMessage

    db = env[0]
    pipeline, models = pipeline_for(
        db, persona_reply=AIMessage(content='{"action":"wait","reason":"Watching for evidence"}')
    )
    env = (db, pipeline, models, *env[3:])
    requests: dict = {}

    async def capture(request, context, next_):
        if context.task == "persona_turn":
            scope = current_context()
            requests.setdefault(scope.run_id, {})[(scope.agent_id, scope.round)] = request.seed
        return await next_(request)

    pipeline._middleware = (*pipeline._middleware, capture)
    turns = DeliberationService(
        pipeline,
        lambda scope: ScopedPersonaMemory(db, pipeline, None, scope),
        policy=RouterPolicy(),
    )
    service = manager(env, turns)
    repeats = RepeatService(service)
    a = await create(repeats, rounds=1)
    b = await create(repeats, parent=a.id, rounds=1)
    await execute(service, a)
    await execute(service, b)
    for left, right in zip(a.members, b.members, strict=True):
        assert requests[left.run_id] and requests[left.run_id] == requests[right.run_id]
    assert requests[a.members[0].run_id] != requests[a.members[1].run_id]
    report = await repeats.results(b.id)
    assert report.comparison_ready and report.noise_bands


async def test_carry_snapshot_is_shared_across_repeats_and_ignores_later_learning(env):
    from app.domain.memory import MemoryScope
    from app.domain.semantic import SemanticBatch, SemanticFact
    from app.infra.models import RunMemorySeedRow
    from app.infra.repositories.memories import MemoryRepository
    from app.infra.repositories.semantic import WorldSemanticRepository
    from app.services.semantic import SemanticMemoryService

    db, pipeline = env[:2]
    world = await add_world(db)
    owner = world.agent_ids[0]

    async def learning(text):
        batch = SemanticBatch(
            id=uuid4(),
            world_id=world.id,
            source_run_id=uuid4(),
            agent_id=owner,
            final_round=1,
            facts=(
                SemanticFact(
                    text=text,
                    importance=6,
                    source_memory_ids=(uuid4(),),
                    source_event_ids=("prior-event",),
                ),
            ),
        )
        async with db.session() as session:
            await WorldSemanticRepository(session, world_id=world.id, agent_id=owner).add(batch)
            await session.commit()
        return batch

    original = await learning("Original learning owned by this actor.")
    service = manager(env, semantic=SemanticMemoryService(db, pipeline, embedder=None))
    repeats = RepeatService(service)
    a = await create(repeats, options=RunOptions(carry_memory=True))
    await learning("Later learning must not leak into another repeat.")
    b = await create(repeats, parent=a.id, options=RunOptions(carry_memory=True))
    assert a.semantic_seed == b.semantic_seed == (original,)
    for member in (*a.members, *b.members):
        await service._prepare({"run_id": str(member.run_id)})
        async with db.session() as session:
            seed = await session.get(RunMemorySeedRow, member.run_id)
            imported = await MemoryRepository(
                session, MemoryScope(run_id=member.run_id, agent_id=owner)
            ).as_of(0)
        assert seed.batch_ids == [str(original.id)]
        assert len(imported) == 1 and "Original learning" in imported[0].text
        assert imported[0].agent_id == owner
        assert imported[0].provenance["source_run_id"] == str(original.source_run_id)
    # Corrupting a prepared manifest cannot produce a trusted paired result.
    async with db.session() as session:
        seed = await session.get(RunMemorySeedRow, b.members[0].run_id)
        seed.batch_ids = []
        await session.commit()
    result = await repeats.results(b.id)
    assert not result.comparison_ready and any("memory seed" in issue for issue in result.issues)
