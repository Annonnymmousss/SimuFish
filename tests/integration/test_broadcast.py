"""Atomic resolution/snapshots, committed-only memory, and fenced retry recovery."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.domain.actions import Post, Wait
from app.domain.broadcast import MemoryDelivery, TokenUsage
from app.infra.db import Database
from app.infra.models import MemoryRow, RefereeRoundRow, SimulationRoundRow
from app.infra.repositories.broadcast import BroadcastRepository
from app.infra.repositories.llm_ledger import PostgresLedger
from app.llm.budget import BudgetGuard
from app.llm.registry import TASK_MODELS
from app.services.broadcast import BroadcastInProgress, BroadcastPending, BroadcastService
from app.services.memory import MemoryService
from app.services.referee import RefereeService, RoundConflict
from langchain_core.messages import AIMessage
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from tests.unit.test_broadcast import batch_for, entry
from tests.unit.test_llm_router import FakeClock, build_router
from tests.unit.test_referee import RUN_ID, buy, config, request


class Clock(FakeClock):
    async def sleep(self, seconds):
        self.advance(max(seconds, 1e-6))
        await asyncio.sleep(0)


def pipeline_for(db, persona_reply=None):
    answer = AIMessage(
        content=json.dumps(
            {
                "scores": [
                    {
                        "score": 6,
                        "reason": "This affects the actor's ability to plan its next move.",
                    }
                ]
            }
        )
    )
    scripts = {TASK_MODELS["importance"]: [answer]}
    if persona_reply is not None:
        scripts[TASK_MODELS["persona_turn"]] = [persona_reply]
    router, models = build_router(scripts, clock=Clock(), llm_mode="live", llm_failover=False)
    # The application also wires this persistent ledger into its shared router.
    router._ledger = PostgresLedger(db)
    router._budget = BudgetGuard(router.ledger, ceiling=500_000)
    return LLMPipeline(router), models


class Probe:
    def __init__(self, db, delegate, *, fail_before=False, fail_after=False, hold=None):
        self.db, self.delegate = db, delegate
        self.fail_before, self.fail_after, self.hold = fail_before, fail_after, hold
        self.calls = 0
        self.started = asyncio.Event()

    async def write_round(self, **kwargs):
        self.calls += 1
        # A separate pool checkout and FOR UPDATE prove the referee lock is gone.
        state = await asyncio.wait_for(RefereeService(self.db).state(kwargs["run_id"]), timeout=2)
        assert state.round_number == kwargs["round_number"]
        assert all(e in state.events for e in kwargs["events"])
        self.started.set()
        if self.hold is not None:
            await self.hold.wait()
        if self.fail_before:
            self.fail_before = False
            raise RuntimeError("memory temporarily unavailable")
        result = await self.delegate.write_round(**kwargs)
        if self.fail_after:
            self.fail_after = False
            raise RuntimeError("crash after memory commit before acknowledgement")
        return result


async def rows(db):
    async with db.session() as session:
        return list(
            (await session.execute(select(MemoryRow).order_by(MemoryRow.agent_id))).scalars()
        )


@pytest.fixture
async def environment(database: Settings):
    db = Database(database.database_url, pool_size=5)
    await RefereeService(db).initialize(config())
    pipeline, models = pipeline_for(db)
    memory = MemoryService(db, pipeline, embedder=None)
    try:
        yield db, pipeline, models, memory
    finally:
        await db.dispose()


async def test_trade_snapshot_memory_audiences_usage_and_immutable_replay(environment):
    db, pipeline, models, memory = environment
    probe = Probe(db, memory)
    service = BroadcastService(db, pipeline, probe)
    batch, schedule = batch_for(("buyer_a", buy()))
    await pipeline.router.ledger.record(entry())
    completed = await service.resolve_and_broadcast(batch, schedule)
    assert completed.memory_status == "complete"
    snapshot = completed.snapshot
    assert snapshot.result.state.balances["buyer_a"]["budget"] == 90
    assert completed.memory_result is not None
    assert completed.memory_result.written == 2
    memories = await rows(db)
    assert {m.agent_id for m in memories} == {"buyer_a", "seller"}
    assert all(m.round == 1 for m in memories)
    assert snapshot.audiences[0].viewers == ("buyer_a", "seller")
    assert snapshot.reach_by_actor["buyer_a"] == 1
    actual = TokenUsage.of(await pipeline.router.ledger.entries_for_run(RUN_ID))
    assert snapshot.usage_total == snapshot.usage_round == actual
    assert actual.calls == 3 and actual.billable_tokens > 0
    frozen = completed.model_dump_json()
    ids = {m.id for m in memories}
    await pipeline.router.ledger.record(entry(task="later-work"))
    await db.dispose()
    fresh_pipeline, _ = pipeline_for(db)
    replay = await BroadcastService(db, fresh_pipeline, Probe(db, memory)).resolve_and_broadcast(
        batch, schedule
    )
    assert replay.model_dump_json() == frozen
    assert {m.id for m in await rows(db)} == ids
    assert probe.calls == 1
    assert sum(model.calls for model in models.values()) == 2


async def test_snapshot_failure_rolls_back_receipt_resources_and_outbox(environment, monkeypatch):
    db, pipeline, _models, memory = environment
    before = await RefereeService(db).state(RUN_ID)
    probe = Probe(db, memory)
    service = BroadcastService(db, pipeline, probe)
    batch, schedule = batch_for(("buyer_a", buy()))
    original = BroadcastRepository.add

    async def broken(self, *args, **kwargs):
        await original(self, *args, **kwargs)
        raise RuntimeError("snapshot write failed after insert")

    monkeypatch.setattr(BroadcastRepository, "add", broken)
    with pytest.raises(RuntimeError, match="snapshot write"):
        await service.resolve_and_broadcast(batch, schedule)
    assert await RefereeService(db).state(RUN_ID) == before
    async with db.session() as session:
        assert await session.scalar(select(func.count()).select_from(RefereeRoundRow)) == 0
        assert await session.scalar(select(func.count()).select_from(SimulationRoundRow)) == 0
    assert probe.calls == 0 and not await rows(db)


async def test_pending_delivery_resumes_after_restart_and_blocks_later_round(environment):
    db, pipeline, _models, memory = environment
    service = BroadcastService(db, pipeline, Probe(db, memory, fail_before=True))
    batch, schedule = batch_for(("buyer_a", buy()))
    with pytest.raises(RuntimeError, match="temporarily"):
        await service.resolve_and_broadcast(batch, schedule)
    pending = await service.snapshot(RUN_ID, 1)
    assert pending.memory_status == "pending" and pending.error_code == "RuntimeError"
    assert (await RefereeService(db).state(RUN_ID)).balances["buyer_a"]["budget"] == 90
    batch2, schedule2 = batch_for(("buyer_a", Wait(reason="Watching")), round_number=2)
    with pytest.raises(BroadcastPending, match="previous"):
        await service.resolve_and_broadcast(batch2, schedule2)
    await db.dispose()
    fresh, _ = pipeline_for(db)
    resumed = BroadcastService(db, fresh, MemoryService(db, fresh, embedder=None))
    done = await resumed.retry_memory(RUN_ID, 1)
    assert done.memory_result is not None
    assert done.memory_status == "complete" and done.memory_result.written == 2
    assert len(await rows(db)) == 2
    assert (await RefereeService(db).state(RUN_ID)).balances["buyer_a"]["budget"] == 90
    next_round = await resumed.resolve_and_broadcast(batch2, schedule2)
    assert next_round.snapshot.result.round_number == 2
    assert next_round.snapshot.metrics.cumulative_actions == 2
    assert next_round.snapshot.usage_round.calls == 1


async def test_memory_commit_then_lost_ack_retries_without_duplicate_memories(environment):
    db, pipeline, _models, memory = environment
    probe = Probe(db, memory, fail_after=True)
    service = BroadcastService(db, pipeline, probe)
    batch, schedule = batch_for(("buyer_a", buy()))
    with pytest.raises(RuntimeError, match="acknowledgement"):
        await service.resolve_and_broadcast(batch, schedule)
    original_ids = {m.id for m in await rows(db)}
    assert len(original_ids) == 2
    completed = await service.retry_memory(RUN_ID, 1)
    assert completed.memory_result is not None
    assert completed.memory_result.written == 0 and completed.memory_result.skipped_duplicate == 2
    assert {m.id for m in await rows(db)} == original_ids
    assert completed.snapshot.usage_round.calls == 4  # Both delivery attempts are retained.
    assert completed.snapshot.metrics.cumulative_actions == 1
    assert (await RefereeService(db).state(RUN_ID)).balances["buyer_a"]["budget"] == 90


async def test_concurrent_retry_is_fenced_while_only_one_delivery_runs(environment):
    db, pipeline, _models, memory = environment
    release = asyncio.Event()
    probe = Probe(db, memory, hold=release)
    service = BroadcastService(db, pipeline, probe)
    batch, schedule = batch_for(("buyer_a", buy()))
    owner = asyncio.create_task(service.resolve_and_broadcast(batch, schedule))
    try:
        await asyncio.wait_for(probe.started.wait(), timeout=2)
        with pytest.raises(BroadcastInProgress):
            await service.resolve_and_broadcast(batch, schedule)
        assert probe.calls == 1
        assert (await service.snapshot(RUN_ID, 1)).memory_status == "delivering"
        release.set()
        completed = await asyncio.wait_for(owner, timeout=5)
        assert await service.resolve_and_broadcast(batch, schedule) == completed
    finally:
        release.set()
        if not owner.done():
            owner.cancel()
        await asyncio.gather(owner, return_exceptions=True)


async def test_expired_lease_can_be_reclaimed_and_stale_worker_cannot_finalize(environment):
    db, pipeline, _models, memory = environment
    service = BroadcastService(db, pipeline, Probe(db, memory, fail_before=True))
    batch, schedule = batch_for(("buyer_a", buy()))
    with pytest.raises(RuntimeError):
        await service.resolve_and_broadcast(batch, schedule)
    stale, current = uuid4(), uuid4()
    async with db.session() as session:
        repo = BroadcastRepository(session, RUN_ID)
        assert await repo.claim(1, stale, 30)
        await session.execute(
            update(SimulationRoundRow).values(lease_until=func.now() - timedelta(seconds=1))
        )
        assert await repo.claim(1, current, 30)
        saved = (await service.snapshot(RUN_ID, 1)).snapshot
        result = MemoryDelivery(
            written=0, skipped_duplicate=0, superseded=0, scored_calls=0, decisions={}
        )
        assert not await repo.complete(1, stale, saved, result)
        await repo.release(1, stale, "stale")
        row = await repo.get(1)
        assert row is not None
        await session.refresh(row)
        assert row.lease_token == current and row.memory_status == "delivering"
        await repo.release(1, current, "reclaimed")
        await session.commit()
    assert (await service.retry_memory(RUN_ID, 1)).memory_status == "complete"


async def test_conflicting_metadata_and_legacy_bypass_cannot_change_completed_round(environment):
    db, pipeline, _models, memory = environment
    service = BroadcastService(db, pipeline, memory)
    batch, schedule = batch_for(("buyer_a", buy()))
    original = await service.resolve_and_broadcast(batch, schedule)
    with pytest.raises(RoundConflict, match="different"):
        await service.resolve_and_broadcast(
            batch, schedule.model_copy(update={"policy": "salience"})
        )
    with pytest.raises(RoundConflict, match="lifecycle"):
        await RefereeService(db).resolve(request(("buyer_a", buy()), round_number=2))
    assert await service.snapshot(RUN_ID, 1) == original


async def test_public_exposure_is_incremental_and_snapshot_usage_survives_restart(environment):
    db, pipeline, _models, memory = environment
    service = BroadcastService(db, pipeline, memory)
    action = Post(reason="Announce", content="A new product update is available.")
    first, schedule = batch_for(("buyer_a", action))
    one = await service.resolve_and_broadcast(first, schedule)
    assert one.memory_result is not None
    assert one.memory_result.written == 8
    assert one.snapshot.reach_by_actor["buyer_a"] == 7
    await db.dispose()
    fresh, _ = pipeline_for(db)
    service = BroadcastService(db, fresh, MemoryService(db, fresh, embedder=None))
    second, schedule2 = batch_for(("buyer_a", action), round_number=2)
    two = await service.resolve_and_broadcast(second, schedule2)
    assert two.snapshot.usage_total.calls == 16 and two.snapshot.usage_round.calls == 8
    assert two.snapshot.reach_by_actor["buyer_a"] == 7
    assert all(e.events == 2 for e in two.snapshot.exposures)
    assert len(await rows(db)) == 16


async def test_rejected_action_creates_only_private_rejection_memory(environment):
    db, pipeline, _models, memory = environment
    service = BroadcastService(db, pipeline, memory)
    batch, schedule = batch_for(("buyer_a", buy(quantity=100)))
    done = await service.resolve_and_broadcast(batch, schedule)
    assert done.snapshot.metrics.round_rejected == 1
    assert done.snapshot.result.state.balances["buyer_a"]["budget"] == 100
    assert done.snapshot.audiences[0].viewers == ("buyer_a",)
    assert [m.agent_id for m in await rows(db)] == ["buyer_a"]
    assert done.snapshot.metrics.resource_totals["budget"] == 800


async def test_cancellation_releases_delivery_for_retry(environment):
    db, pipeline, _models, memory = environment
    release = asyncio.Event()
    probe = Probe(db, memory, hold=release)
    service = BroadcastService(db, pipeline, probe)
    batch, schedule = batch_for(("buyer_a", buy()))
    task = asyncio.create_task(service.resolve_and_broadcast(batch, schedule))
    await asyncio.wait_for(probe.started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await service.snapshot(RUN_ID, 1)).memory_status == "pending"
    release.set()
    assert (await service.retry_memory(RUN_ID, 1)).memory_status == "complete"


async def test_database_refuses_half_present_lease(environment):
    db, pipeline, _models, memory = environment
    service = BroadcastService(db, pipeline, Probe(db, memory, fail_before=True))
    batch, schedule = batch_for(("buyer_a", buy()))
    with pytest.raises(RuntimeError):
        await service.resolve_and_broadcast(batch, schedule)
    with pytest.raises(IntegrityError):
        async with db.session() as session:
            await session.execute(update(SimulationRoundRow).values(lease_token=uuid4()))
            await session.commit()


async def test_empty_due_set_persists_an_idle_round_without_memory_model_calls(environment):
    db, pipeline, models, memory = environment
    batch, schedule = batch_for()
    done = await BroadcastService(db, pipeline, memory).resolve_and_broadcast(batch, schedule)
    assert done.memory_status == "complete" and done.memory_result is not None
    assert done.memory_result.written == done.memory_result.scored_calls == 0
    assert not done.snapshot.audiences and not done.snapshot.exposures
    assert done.snapshot.metrics.round_actions == 0 and done.snapshot.usage_total.calls == 0
    assert not models and not await rows(db)
    assert (await RefereeService(db).state(RUN_ID)).round_number == 1


async def test_lost_ledger_history_cannot_advance_the_next_round(environment):
    db, pipeline, _models, memory = environment
    batch, schedule = batch_for(("buyer_a", buy()))
    done = await BroadcastService(db, pipeline, memory).resolve_and_broadcast(batch, schedule)
    assert done.snapshot.usage_total.calls > 0
    empty_router, _ = build_router({}, llm_mode="live")
    empty_pipeline = LLMPipeline(empty_router)
    next_batch, next_schedule = batch_for(("buyer_a", Wait(reason="Watching")), round_number=2)
    with pytest.raises(ValueError):
        await BroadcastService(
            db, empty_pipeline, MemoryService(db, empty_pipeline, embedder=None)
        ).resolve_and_broadcast(next_batch, next_schedule)
    assert await RefereeService(db).state(RUN_ID) == done.snapshot.result.state
    async with db.session() as session:
        assert await session.scalar(select(func.count()).select_from(SimulationRoundRow)) == 1


async def test_deliberation_to_resolution_memory_and_next_perception(environment):
    from app.domain.memory import MemoryScope
    from app.infra.repositories.memories import MemoryRepository
    from app.memory.packing import pack
    from app.services.deliberation import DeliberationService
    from app.services.perception import PerceptionService
    from app.services.personas import ScopedPersonaMemory

    from tests.integration.test_belief_revision import ConstantEmbedder, observe

    db, _pipeline, _models, _memory = environment
    scope = MemoryScope(run_id=RUN_ID, agent_id="buyer_a")
    evidence = await observe(
        db,
        scope,
        "A confirmed Product quote supports this purchase.",
        round_number=0,
        actor="seller",
        importance=10,
    )
    embedder = ConstantEmbedder()
    async with db.session() as session:
        [vector] = await embedder.embed([evidence.text])
        await MemoryRepository(session, scope).set_embeddings(
            {evidence.id: vector}, model=embedder.model
        )
        await session.commit()
    tag = pack([evidence]).items[0].tag
    action = buy().model_copy(update={"citations": (tag,)})
    reply = AIMessage(content=json.dumps(action.model_dump(mode="json")))
    pipeline, _ = pipeline_for(db, reply)

    def memory_for(scope):
        return ScopedPersonaMemory(db, pipeline, embedder, scope)

    run = config()
    before = await RefereeService(db).state(RUN_ID)
    _placeholder, schedule = batch_for(("buyer_a", buy()))
    proposed = await DeliberationService(pipeline, memory_for).deliberate(
        run,
        before,
        schedule,
        action_risks={"buyer_a": {"buy": 0.1}},
        questions={"buyer_a": "Should I buy Product?"},
    )
    assert proposed.request.actions[0].action.action == "buy" and proposed.failed_turns == 0
    done = await BroadcastService(
        db, pipeline, MemoryService(db, pipeline, embedder=None)
    ).resolve_and_broadcast(proposed, schedule)
    assert done.snapshot.metrics.round_accepted == 1
    assert done.snapshot.last_action_rounds == {"buyer_a": 1}
    assert done.snapshot.usage_total.calls == 3
    perception = PerceptionService(pipeline)
    buyer = await perception.for_agent(
        run, done.snapshot.result.state, agent_id="buyer_a", last_action_round=1
    )
    outsider = await perception.for_agent(run, done.snapshot.result.state, agent_id="buyer_b")
    assert [e.id for e in buyer.recent] == [done.snapshot.result.events[0].id]
    assert all(e.id != done.snapshot.result.events[0].id for e in outsider.recent)
    assert {m.agent_id for m in await rows(db) if m.round == 1} == {"buyer_a", "seller"}
