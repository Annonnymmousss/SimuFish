"""Managed graph controls, ownership, carry-over and restart safety on Postgres."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from app.agents.graph.checkpointer import checkpointer
from app.api.exception_handlers import register_exception_handlers
from app.api.v1.runs import router
from app.core.errors import ConflictError
from app.domain.halting import HaltingConfig
from app.domain.memory import MemoryScope
from app.domain.run_control import RunOptions
from app.domain.semantic import SemanticBatch, SemanticFact
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.infra.models import RunMemorySeedRow, WorldRow
from app.infra.repositories.execution import ExecutionRepository
from app.infra.repositories.memories import MemoryRepository
from app.infra.repositories.semantic import WorldSemanticRepository
from app.infra.repositories.stream import StreamRepository
from app.services.broadcast import BroadcastService
from app.services.memory import MemoryService
from app.services.runs import RunService
from app.services.semantic import SemanticMemoryService
from app.services.stream import RunStreamService
from fastapi import FastAPI

from tests.integration.test_broadcast import Probe, pipeline_for
from tests.integration.test_execution import Turns
from tests.unit.test_referee import RUN_ID, config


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


def manager(env, turns=None, *, writer=None, semantic=None, service_type=RunService):
    db, pipeline, _, bus, saver = env
    if turns is None:
        turns = Turns()
    return service_type(
        db,
        pipeline,
        turns,
        BroadcastService(db, pipeline, writer or MemoryService(db, pipeline, embedder=None)),
        saver,
        bus=bus,
        semantic=semantic,
    )


async def eventually(predicate):
    async with asyncio.timeout(10):
        while not await predicate():  # noqa: ASYNC110 — observe durable asynchronous transitions
            await asyncio.sleep(0.005)


async def status_is(service, run_id, status):
    return (await service.report(run_id)).execution.status == status


async def add_world(db):
    world = config().world
    async with db.session() as session:
        session.add(
            WorldRow(
                id=world.id,
                scenario_id=world.scenario_id,
                build_id=uuid4(),
                version=world.version,
                entities=[e.model_dump(mode="json") for e in world.entities],
                relationships=[],
                rules=[],
                agent_profiles=[p.model_dump(mode="json") for p in world.agent_profiles],
                approved_by="control-test",
            )
        )
        await session.commit()
    return world


async def journal(db, run_id=RUN_ID):
    async with db.session() as session:
        return await StreamRepository(session, run_id).after(0, limit=10000)


async def test_managed_graph_completes_and_replays_without_new_world_or_memory_writes(env):
    service = manager(env)
    await service.register(config(), halting=HaltingConfig(max_rounds=3, convergence=False))
    report = await service.work(RUN_ID)
    assert report.execution.status == "completed" and report.final_state.round_number == 3
    assert all(r.memory_status == "complete" for r in report.trace)
    before = await journal(env[0])
    assert before[-1].kind == "run_done"
    assert await service.work(RUN_ID) == report
    assert await journal(env[0]) == before
    assert not service._tasks
    await service.close()


async def test_recent_receipts_are_the_tail_of_the_trace(env):
    """Graph nodes read only the last rounds; that tail must equal the full trace's."""
    service = manager(env)
    await service.register(config(), halting=HaltingConfig(max_rounds=4, convergence=False))
    report = await service.work(RUN_ID)
    async with env[0].session() as session:
        repo = ExecutionRepository(session, RUN_ID)
        assert await repo.recent(3) == report.trace[-3:]
        assert await repo.recent(1) == report.trace[-1:]
        assert await repo.recent(10) == report.trace
    await service.close()


async def test_pause_interrupt_and_resume_command_keep_stream_open(env):
    hold = asyncio.Event()
    turns = Turns(hold=hold)
    service = manager(env, turns)
    await service.register(config(), halting=HaltingConfig(max_rounds=2, convergence=False))
    service.launch(RUN_ID)
    await asyncio.wait_for(turns.started.wait(), 3)
    await service.request(RUN_ID, "paused")
    assert (await service.inspect(RUN_ID)).requested_action == "paused"
    assert (await service.report(RUN_ID)).execution.status == "running"
    hold.set()
    await eventually(lambda: status_is(service, RUN_ID, "paused"))
    await asyncio.sleep(0.02)
    paused = await service.report(RUN_ID)
    assert paused.final_state.round_number == 1
    state = await service.graph.aget_state({"configurable": {"thread_id": f"simulation:{RUN_ID}"}})
    assert any(t.interrupts for t in state.tasks)
    assert not any(r.kind == "run_done" for r in await journal(env[0]))
    await service.request(RUN_ID, "running")
    await eventually(lambda: status_is(service, RUN_ID, "completed"))
    assert (await service.report(RUN_ID)).final_state.round_number == 2
    assert [r.kind for r in await journal(env[0])].count("run_done") == 1
    await service.close()


async def test_error_budget_pause_resumes_same_committed_batch_without_reproposal(env):
    turns = Turns(failures=1)
    service = manager(env, turns)
    await service.register(config(), halting=HaltingConfig(max_rounds=1))
    paused = await service.work(RUN_ID)
    assert paused.execution.reason == "error_budget" and paused.trace[0].memory_status == "pending"
    assert len(turns.calls) == 1
    assert [r.kind for r in await journal(env[0])][-1] == "error"
    await service.request(RUN_ID, "running")
    await eventually(lambda: status_is(service, RUN_ID, "completed"))
    assert len(turns.calls) == 1
    assert (await service.report(RUN_ID)).trace[0].memory_status == "complete"
    await service.close()


async def test_cancel_during_memory_cleans_delivery_and_prevents_resume(env):
    db, pipeline, _, _, _ = env
    hold = asyncio.Event()
    probe = Probe(db, MemoryService(db, pipeline, embedder=None), hold=hold)
    service = manager(env, writer=probe)
    await service.register(config())
    service.launch(RUN_ID)
    await asyncio.wait_for(probe.started.wait(), 3)
    await service.request(RUN_ID, "cancelled")
    await eventually(lambda: status_is(service, RUN_ID, "cancelled"))
    report = await service.report(RUN_ID)
    assert report.final_state.round_number == 1 and report.trace[0].memory_status == "pending"
    assert report.trace[0].error_code is not None
    with pytest.raises(ConflictError):
        await service.request(RUN_ID, "running")
    assert (await service.request(RUN_ID, "cancelled")).execution.status == "cancelled"
    await service.close()


async def test_cancel_before_start_skips_all_model_and_lifecycle_work(env):
    class Lifecycle:
        async def prepare_run(self, **kwargs):
            raise AssertionError("cancelled run must not prepare")

        async def finish_run(self, **kwargs):
            raise AssertionError("cancelled run must not export")

    service = manager(env, semantic=Lifecycle())
    await service.register(config())
    await service.request(RUN_ID, "cancelled")
    await eventually(lambda: status_is(service, RUN_ID, "cancelled"))
    assert not (await service.report(RUN_ID)).trace
    assert not env[2]
    await service.close()


async def test_worker_ownership_and_shutdown_leave_checkpoint_resumable(env):
    hold = asyncio.Event()
    turns = Turns(hold=hold)
    service = manager(env, turns)
    await service.register(config(), halting=HaltingConfig(max_rounds=1))
    service.launch(RUN_ID)
    await asyncio.wait_for(turns.started.wait(), 3)
    other = manager(env)
    with pytest.raises(ConflictError):
        await other.work(RUN_ID)
    await service.close()
    assert not service._tasks
    report = await other.work(RUN_ID)
    assert report.execution.status == "completed" and report.final_state.round_number == 1
    await other.close()


@pytest.mark.parametrize("carry", [False, True])
async def test_semantic_preparation_freezes_opt_in_and_preserves_owner(env, carry):
    db, pipeline, _, _, _ = env
    world = await add_world(db)
    async with db.session() as session:
        await WorldSemanticRepository(session, world_id=world.id, agent_id="buyer_a").add(
            SemanticBatch(
                id=uuid4(),
                world_id=world.id,
                source_run_id=uuid4(),
                agent_id="buyer_a",
                final_round=2,
                facts=(
                    SemanticFact(
                        text="Prior evidence suggests support quality matters.",
                        importance=8,
                        source_memory_ids=(uuid4(),),
                        source_event_ids=("prior-event",),
                    ),
                ),
            )
        )
        await session.commit()
    service = manager(env, semantic=SemanticMemoryService(db, pipeline, embedder=None))
    await service.register(config(), options=RunOptions(carry_memory=carry))
    await service.request(RUN_ID, "paused")
    await eventually(lambda: status_is(service, RUN_ID, "paused"))
    async with db.session() as session:
        seed = await session.get(RunMemorySeedRow, RUN_ID)
        assert seed is not None and seed.carry_memory is carry
        buyer = await MemoryRepository(
            session, MemoryScope(run_id=RUN_ID, agent_id="buyer_a")
        ).as_of(0)
        other = await MemoryRepository(
            session, MemoryScope(run_id=RUN_ID, agent_id="buyer_b")
        ).as_of(0)
    assert len(buyer) == int(carry) and not other
    assert (await service.inspect(RUN_ID)).execution.carry_memory is carry
    with pytest.raises(ConflictError):
        await service.register(config(), options=RunOptions(carry_memory=not carry))
    await service.close()


async def test_completion_exports_once_and_cancel_skips_export(env):
    class Lifecycle:
        def __init__(self):
            self.prepared, self.finished = [], []

        async def prepare_run(self, **kwargs):
            self.prepared.append(kwargs)
            return 0

        async def finish_run(self, **kwargs):
            self.finished.append(kwargs)
            return 0

    lifecycle = Lifecycle()
    service = manager(env, semantic=lifecycle)
    await service.register(config(), halting=HaltingConfig(max_rounds=1))
    await service.work(RUN_ID)
    await service.work(RUN_ID)
    assert len(lifecycle.prepared) == len(lifecycle.finished) == 1
    assert lifecycle.prepared[0]["carry_memory"] is False
    assert lifecycle.finished[0]["final_round"] == 1
    await service.close()


async def test_api_create_inspect_pause_resume_cancel_and_unknown_world(env):
    db, _, _, bus, _ = env
    world = await add_world(db)
    hold = asyncio.Event()
    turns = Turns(hold=hold)
    service = manager(env, turns)
    app = FastAPI()
    app.state.db, app.state.runs = db, service
    app.state.run_stream = RunStreamService(db, bus)
    app.include_router(router, prefix="/api/v1")
    register_exception_handlers(app)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            missing = await client.post("/api/v1/runs", json={"world_id": str(uuid4())})
            assert missing.status_code == 404
            created = await client.post(
                "/api/v1/runs", json={"world_id": str(world.id), "rounds": 3}
            )
            assert created.status_code == 201
            data = created.json()
            run_id = data["run_id"]
            assert data["execution"]["carry_memory"] is False
            await asyncio.wait_for(turns.started.wait(), 3)
            url = f"/api/v1/runs/{run_id}"
            assert (await client.post(url + "/pause")).status_code == 202
            hold.set()
            from uuid import UUID

            identifier = UUID(run_id)
            await eventually(lambda: status_is(service, identifier, "paused"))
            assert (await client.get(url)).json()["execution"]["status"] == "paused"
            assert (await client.post(url + "/cancel")).status_code == 202
            await eventually(lambda: status_is(service, identifier, "cancelled"))
            assert (await client.post(url + "/resume")).status_code == 409
            assert (await client.get(f"/api/v1/runs/{uuid4()}")).status_code == 404
    finally:
        await service.close()


@pytest.mark.parametrize("crash_mode", ["after_ack", "before_ack"])
async def test_sigkill_at_round_seven_matches_uninterrupted_ids_and_memories(
    env, database, crash_mode
):
    import signal
    import subprocess
    import sys

    from app.infra.models import MemoryRow, RefereeRunRow, TokenLedgerRow
    from sqlalchemy import delete, select

    db, _, _, _, saver = env
    service = manager(env)
    policy = HaltingConfig(max_rounds=15, convergence=False)
    # Same run identity in two isolated passes gives a genuine ID-level diff,
    # rather than normalizing away IDs from unrelated runs.
    await service.register(config(), halting=policy)
    baseline = await service.work(RUN_ID)
    baseline_ids = [e.id for e in baseline.final_state.events]
    baseline_events = [e.model_dump(mode="json") for e in baseline.final_state.events]
    async with db.session() as session:
        baseline_memories = set(
            (
                await session.execute(
                    select(MemoryRow.agent_id, MemoryRow.dedupe_key).where(
                        MemoryRow.run_id == RUN_ID
                    )
                )
            ).all()
        )
        await session.execute(delete(RefereeRunRow).where(RefereeRunRow.run_id == RUN_ID))
        await session.execute(delete(MemoryRow).where(MemoryRow.run_id == RUN_ID))
        await session.execute(delete(TokenLedgerRow).where(TokenLedgerRow.run_id == RUN_ID))
        await session.commit()
    await saver.adelete_thread(f"simulation:{RUN_ID}")
    fresh_pipeline, fresh_models = pipeline_for(db)
    fresh_env = db, fresh_pipeline, fresh_models, env[3], saver
    fresh = manager(fresh_env)
    await fresh.register(config(), halting=policy)
    child = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            "-m",
            "tests.integration.run_control_child",
            database.database_url,
            str(RUN_ID),
            crash_mode,
        ],
        capture_output=True,
        timeout=90,
        check=False,
    )
    assert child.returncode == -signal.SIGKILL
    interrupted = await fresh.report(RUN_ID)
    assert interrupted.final_state.round_number == 7
    assert interrupted.trace[-1].memory_status == (
        "complete" if crash_mode == "after_ack" else "delivering"
    )
    checkpoint = await fresh.graph.aget_state(
        {"configurable": {"thread_id": f"simulation:{RUN_ID}"}}
    )
    assert checkpoint.next == ("deliver",)
    restored = await fresh.work(RUN_ID)
    assert restored.execution.status == "completed" and restored.final_state.round_number == 15
    assert [e.id for e in restored.final_state.events] == baseline_ids
    assert [e.model_dump(mode="json") for e in restored.final_state.events] == baseline_events
    async with db.session() as session:
        restored_memories = (
            await session.execute(
                select(MemoryRow.agent_id, MemoryRow.dedupe_key).where(MemoryRow.run_id == RUN_ID)
            )
        ).all()
    assert len(restored_memories) == len(set(restored_memories))
    assert set(restored_memories) == baseline_memories
    assert restored.final_state.balances == baseline.final_state.balances
    assert len([r for r in await journal(db) if r.kind == "run_done"]) == 1
    await service.close()
    await fresh.close()


async def test_two_actual_persona_runs_share_contended_priority_queue_without_starvation(env):
    import json

    from app.domain.actions import Wait
    from app.llm.budget import current_context
    from app.llm.limits import Bucket
    from app.services.deliberation import DeliberationService
    from app.services.personas import ScopedPersonaMemory
    from langchain_core.messages import AIMessage

    db, _, _, bus, saver = env
    pipeline, _ = pipeline_for(
        db, AIMessage(content=json.dumps(Wait(reason="Watch the market").model_dump(mode="json")))
    )
    delegate = DeliberationService(
        pipeline, lambda scope: ScopedPersonaMemory(db, pipeline, None, scope)
    )
    both = asyncio.Event()
    arrivals = set()

    class ConcurrentTurns:
        async def deliberate(self, run, state, schedule, **kwargs):
            if schedule.round_number == 1:
                arrivals.add(run.run_id)
                if len(arrivals) == 2:
                    both.set()
                await both.wait()
            return await delegate.deliberate(run, state, schedule, **kwargs)

    spec = pipeline.router.candidates("persona_turn")[0]
    limiter = pipeline.router.limiter.for_spec(spec)
    limiter._rpm = Bucket.per_minute(1, limiter.clock())
    original = limiter.acquire
    admitted = []
    queued = []

    async def tracked(**kwargs):
        queued.append(limiter.queue_depth)
        await original(**kwargs)
        admitted.append(current_context().run_id)

    limiter.acquire = tracked
    service = manager((db, pipeline, env[2], bus, saver), ConcurrentTurns())
    first = config()
    second = first.model_copy(update={"run_id": uuid4()})
    for run in (first, second):
        await service.register(run, halting=HaltingConfig(max_rounds=3, convergence=False))
    reports = await asyncio.wait_for(
        asyncio.gather(service.work(first.run_id), service.work(second.run_id)), 15
    )
    assert all(
        r.execution.status == "completed" and r.final_state.round_number == 3 for r in reports
    )
    assert max(queued) > 0 and limiter.queue_depth == 0
    assert {first.run_id, second.run_id} <= set(admitted[:8])
    for report in reports:
        assert all(t.source == "model" for receipt in report.trace for t in receipt.snapshot.turns)
        assert all(
            event.id
            not in {
                e.id for e in reports[1 - reports.index(report)].final_state.events if e.round > 0
            }
            for event in report.final_state.events
            if event.round > 0
        )
    await service.close()


async def test_actual_core_reader_and_semantic_completion_are_composed(env):
    import json

    from app.domain.actions import Wait
    from app.infra.models import WorldSemanticMemoryRow
    from app.llm.registry import TASK_MODELS
    from app.services.deliberation import DeliberationService
    from app.services.personas import ScopedPersonaMemory
    from langchain_core.messages import AIMessage
    from sqlalchemy import func, select

    db, _, _, bus, saver = env
    await add_world(db)
    pipeline, models = pipeline_for(
        db,
        AIMessage(
            content=json.dumps(Wait(reason="Respect my standing policy").model_dump(mode="json"))
        ),
    )
    marker = "My standing policy is to verify every market claim before spending."
    async with db.session() as session:
        for profile in config().world.agent_profiles:
            await MemoryRepository(
                session, MemoryScope(run_id=RUN_ID, agent_id=profile.agent_id)
            ).write_core_memory(marker, at_round=0)
        await session.commit()
    turns = DeliberationService(
        pipeline, lambda scope: ScopedPersonaMemory(db, pipeline, None, scope)
    )
    service = RunService(
        db,
        pipeline,
        turns,
        BroadcastService(db, pipeline, MemoryService(db, pipeline, embedder=None)),
        saver,
        bus=bus,
        semantic=SemanticMemoryService(db, pipeline, embedder=None),
    )
    await service.register(config(), halting=HaltingConfig(max_rounds=1))
    report = await service.work(RUN_ID)
    assert report.execution.status == "completed"
    assert all(t.source == "model" for t in report.trace[0].snapshot.turns)
    assert marker in "\n".join(
        str(m.content) for m in models[TASK_MODELS["persona_turn"]].last_messages
    )
    async with db.session() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(WorldSemanticMemoryRow)
            .where(WorldSemanticMemoryRow.source_run_id == RUN_ID)
        )
        assert count == len(config().world.agent_ids)
    await service.work(RUN_ID)
    async with db.session() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(WorldSemanticMemoryRow)
                .where(WorldSemanticMemoryRow.source_run_id == RUN_ID)
            )
            == count
        )
    await service.close()


async def test_semantic_publication_seals_completed_world_before_export(env):
    started, hold = asyncio.Event(), asyncio.Event()

    class Lifecycle:
        async def prepare_run(self, **kwargs):
            return 0

        async def finish_run(self, **kwargs):
            started.set()
            await hold.wait()
            return 0

    service = manager(env, semantic=Lifecycle())
    await service.register(config(), halting=HaltingConfig(max_rounds=1))
    service.launch(RUN_ID)
    await asyncio.wait_for(started.wait(), 3)
    assert (await service.report(RUN_ID)).execution.status == "finalizing"
    for intent in ("paused", "cancelled"):
        with pytest.raises(ConflictError):
            await service.request(RUN_ID, intent)
    # A shutdown is recoverable even during export. The new worker retries the
    # finish node, while the seal prevents cancellation from retracting provenance.
    await service.close()
    hold.set()
    fresh = manager(env, semantic=Lifecycle())
    report = await fresh.work(RUN_ID)
    assert report.execution.status == "completed" and len(report.trace) == 1
    await fresh.close()


async def test_resume_from_another_manager_cannot_lose_interrupt_handoff(env):
    paused, release = asyncio.Event(), asyncio.Event()

    class SlowPause(RunService):
        async def _control(self, state, resumed):
            decision = await super()._control(state, resumed)
            if decision == "paused" and not resumed:
                paused.set()
                await release.wait()
            return decision

    hold = asyncio.Event()
    turns = Turns(hold=hold)
    first = manager(env, turns, service_type=SlowPause)
    second = manager(env)
    await first.register(config(), halting=HaltingConfig(max_rounds=2, convergence=False))
    first.launch(RUN_ID)
    await asyncio.wait_for(turns.started.wait(), 3)
    await first.request(RUN_ID, "paused")
    hold.set()
    await asyncio.wait_for(paused.wait(), 3)
    # Status is durable but the old process still owns the lock and has not yet
    # written the interrupt checkpoint. Resume must survive that exact gap.
    await second.request(RUN_ID, "running")
    await asyncio.sleep(0.02)
    release.set()
    await eventually(lambda: status_is(second, RUN_ID, "completed"))
    report = await second.report(RUN_ID)
    assert len(report.trace) == 2
    assert len([r for r in await journal(env[0]) if r.kind == "run_done"]) == 1
    await first.close()
    await second.close()


async def test_managed_budget_stop_keeps_trace_and_never_calls_provider(env):
    import json

    from app.domain.actions import Wait
    from app.llm.budget import BudgetGuard
    from app.services.deliberation import DeliberationService
    from app.services.personas import ScopedPersonaMemory
    from langchain_core.messages import AIMessage

    from tests.unit.test_broadcast import entry

    db, _, _, bus, saver = env
    pipeline, models = pipeline_for(
        db, AIMessage(content=json.dumps(Wait(reason="Observe").model_dump(mode="json")))
    )
    pipeline.router._budget = BudgetGuard(pipeline.router.ledger, ceiling=1)
    await pipeline.router.ledger.record(entry())
    turns = DeliberationService(
        pipeline, lambda scope: ScopedPersonaMemory(db, pipeline, None, scope)
    )
    service = RunService(
        db,
        pipeline,
        turns,
        BroadcastService(db, pipeline, MemoryService(db, pipeline, embedder=None)),
        saver,
        bus=bus,
    )
    await service.register(config())
    report = await service.work(RUN_ID)
    assert report.execution.status == "stopped" and report.execution.reason == "budget_exhausted"
    assert report.final_state.round_number == 1 and report.trace[0].memory_status == "pending"
    assert all(t.source == "budget_exhausted" for t in report.trace[0].snapshot.turns)
    assert not models
    assert [r.kind for r in await journal(db)][-2:] == ["error", "run_done"]
    await service.close()


async def test_managed_run_cannot_bypass_owned_snapshot_path(env):
    from app.services.referee import RefereeService, RoundConflict

    from tests.unit.test_broadcast import batch_for
    from tests.unit.test_referee import buy

    service = manager(env)
    await service.register(config())
    batch, schedule = batch_for(("buyer_a", buy()))
    with pytest.raises(RoundConflict):
        await service.broadcast.resolve_and_broadcast(batch, schedule)
    with pytest.raises(RoundConflict):
        await RefereeService(env[0]).resolve(batch.request)
    assert (await service.report(RUN_ID)).final_state.round_number == 0
    await service.close()


async def test_losing_worker_lock_cancels_stale_worker_and_allows_recovery(env):
    from hashlib import sha256

    from sqlalchemy import text

    hold = asyncio.Event()
    turns = Turns(hold=hold)
    service = manager(env, turns)
    await service.register(config(), halting=HaltingConfig(max_rounds=1))
    service.launch(RUN_ID)
    await asyncio.wait_for(turns.started.wait(), 3)
    raw_key = int.from_bytes(sha256(f"run-worker:{RUN_ID}".encode()).digest()[:8], "big")
    async with env[0].session() as session:
        killed = await session.scalar(
            text("""
            SELECT pg_terminate_backend(pid) FROM pg_locks
            WHERE locktype = 'advisory' AND granted
              AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
              AND classid::bigint = :high AND objid::bigint = :low
        """),
            {"high": raw_key >> 32, "low": raw_key & 0xFFFFFFFF},
        )
        assert killed is True

    async def stopped():
        return not service._tasks

    await eventually(stopped)
    assert (await service.inspect(RUN_ID)).requested_action == "running"
    other = manager(env)
    report = await other.work(RUN_ID)
    assert report.execution.status == "completed" and report.final_state.round_number == 1
    assert len([r for r in await journal(env[0]) if r.kind == "run_done"]) == 1
    await service.close()
    await other.close()


async def test_graceful_shutdown_pauses_at_a_checkpoint_and_resumes_on_boot(env):
    """close(grace) lets the round reach its gate; the next process continues it."""
    hold = asyncio.Event()
    turns = Turns(hold=hold)
    service = manager(env, turns)
    await service.register(config(), halting=HaltingConfig(max_rounds=3, convergence=False))
    service.launch(RUN_ID)
    await asyncio.wait_for(turns.started.wait(), 3)
    closing = asyncio.create_task(service.close(grace=5))
    await asyncio.sleep(0.05)
    hold.set()
    await closing

    paused = await service.report(RUN_ID)
    assert (paused.execution.status, paused.execution.reason) == ("paused", "shutdown")
    assert paused.final_state.round_number == 1, "the in-flight round finished, not lost"
    assert (await service.inspect(RUN_ID)).requested_action == "running", "intent untouched"
    graph = await service.graph.aget_state({"configurable": {"thread_id": f"simulation:{RUN_ID}"}})
    assert any(t.interrupts for t in graph.tasks), "stopped at a gate, i.e. a checkpoint"

    restarted = manager(env)
    assert await restarted.resume_interrupted() == [RUN_ID]
    await eventually(lambda: status_is(restarted, RUN_ID, "completed"))
    assert (await restarted.report(RUN_ID)).final_state.round_number == 3
    assert [r.kind for r in await journal(env[0])].count("run_done") == 1
    await restarted.close()


async def test_a_drain_timeout_cancels_and_boot_resumes_from_the_last_checkpoint(env):
    hold = asyncio.Event()
    turns = Turns(hold=hold)
    service = manager(env, turns)
    await service.register(config(), halting=HaltingConfig(max_rounds=2, convergence=False))
    service.launch(RUN_ID)
    await asyncio.wait_for(turns.started.wait(), 3)
    await service.close(grace=0.2)  # the held round never reaches its gate
    assert (await service.report(RUN_ID)).execution.status == "running"

    restarted = manager(env)
    assert await restarted.resume_interrupted() == [RUN_ID]
    await eventually(lambda: status_is(restarted, RUN_ID, "completed"))
    assert (await restarted.report(RUN_ID)).final_state.round_number == 2
    await restarted.close()


async def test_boot_resume_leaves_user_paused_and_finished_runs_alone(env):
    hold = asyncio.Event()
    turns = Turns(hold=hold)
    service = manager(env, turns)
    await service.register(config(), halting=HaltingConfig(max_rounds=2, convergence=False))
    service.launch(RUN_ID)
    await asyncio.wait_for(turns.started.wait(), 3)
    await service.request(RUN_ID, "paused")
    hold.set()
    await eventually(lambda: status_is(service, RUN_ID, "paused"))
    await service.close()
    assert await manager(env).resume_interrupted() == []
