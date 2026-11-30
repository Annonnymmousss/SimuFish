"""Journal atomicity, reconnect replay, real execution events and subscriber teardown."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from app.api.exception_handlers import register_exception_handlers
from app.api.v1.runs import router
from app.core.errors import DomainValidationError
from app.domain.halting import HaltingConfig
from app.domain.memory import MemoryScope
from app.domain.stream import StreamMessage
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.infra.repositories.memories import MemoryRepository
from app.infra.repositories.stream import StreamRepository
from app.services.broadcast import BroadcastService
from app.services.execution import ExecutionService
from app.services.memory import MemoryService
from app.services.referee import RefereeService
from app.services.stream import RunStreamService
from fastapi import FastAPI

from tests.integration.test_broadcast import pipeline_for
from tests.integration.test_execution import Turns
from tests.unit.test_referee import RUN_ID, config


def message(key="test", *, kind="event", round_number=1, **data):
    return StreamMessage(key=key, kind=kind, round_number=round_number, data=data)


@pytest.fixture
async def env(database):
    db = Database(database.database_url, pool_size=5)
    await RefereeService(db).initialize(config())
    bus = RunEventBus()
    stream = RunStreamService(db, bus, heartbeat_seconds=0.03, poll_seconds=0.01)
    try:
        yield db, bus, stream
    finally:
        bus.close()
        await db.dispose()


async def append(db, *messages):
    async with db.session() as session:
        await StreamRepository(session, RUN_ID).append(messages)
        await session.commit()


async def records(db):
    async with db.session() as session:
        return await StreamRepository(session, RUN_ID).after(0, limit=10000)


async def wait_subscribers(bus, count):
    async with asyncio.timeout(3):
        while bus.subscriber_count != count:  # noqa: ASYNC110 — observe subscriber registration
            await asyncio.sleep(0.001)


def decode(frame):
    return json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))


async def test_commit_order_rollback_idempotence_and_run_isolation(env):
    db, _, _ = env
    async with db.session() as session:
        await StreamRepository(session, RUN_ID).append([message("rollback")])
        # Session close rolls this insertion back.
    assert not await records(db)
    started = asyncio.Event()

    async def later():
        async with db.session() as session:
            started.set()
            await StreamRepository(session, RUN_ID).append([message("second")])
            await session.commit()

    async with db.session() as session:
        await StreamRepository(session, RUN_ID).append([message("first")])
        pending = asyncio.create_task(later())
        await started.wait()
        await asyncio.sleep(0.01)
        assert not pending.done()
        assert not await records(db)
        await session.commit()
    await asyncio.wait_for(pending, 3)
    await append(db, message("first", ignored="different retry payload"))
    rows = await records(db)
    assert [(r.sequence, r.key) for r in rows] == [(1, "first"), (2, "second")]
    assert rows[0].data == {}
    async with db.session() as session:
        assert not await StreamRepository(session, uuid4()).after(0)


async def test_backfill_paging_and_resume_terminal_cursor(env):
    db, bus, stream = env
    await append(
        db, *(message(f"e:{i}", index=i) for i in range(260)), message("run_done", kind="run_done")
    )
    baseline = asyncio.all_tasks()
    all_frames = [f async for f in stream.frames(RUN_ID)]
    assert len(all_frames) == 261
    assert [decode(f)["sequence"] for f in all_frames] == list(range(1, 262))
    cursor = await stream.validate(RUN_ID, f"{RUN_ID}:128")
    remaining = [f async for f in stream.frames(RUN_ID, cursor=cursor)]
    assert [decode(f)["sequence"] for f in remaining] == list(range(129, 262))
    assert await stream.terminal_at(RUN_ID, 261)
    assert not [f async for f in stream.frames(RUN_ID, cursor=261)]
    assert bus.subscriber_count == 0 and asyncio.all_tasks() == baseline


async def test_subscribe_before_backfill_does_not_lose_commit(env, monkeypatch):
    db, bus, stream = env
    original = StreamRepository.after
    injected = False

    async def after(repo, sequence, **kwargs):
        nonlocal injected
        rows = await original(repo, sequence, **kwargs)
        if not injected:
            injected = True
            assert bus.subscriber_count == 1
            await append(db, message("raced"), message("run_done", kind="run_done"))
            bus.notify(RUN_ID)
        return rows

    monkeypatch.setattr(StreamRepository, "after", after)
    frames = await asyncio.wait_for(collect(stream), 3)
    assert [decode(f)["key"] for f in frames] == ["raced", "run_done"]


async def collect(stream):
    return [f async for f in stream.frames(RUN_ID) if f.startswith("id:")]


async def test_idle_heartbeat_releases_pool_and_cancel_cleans_up(env):
    db, bus, stream = env
    generator = stream.frames(RUN_ID)
    task = asyncio.create_task(anext(generator))
    await wait_subscribers(bus, 1)
    await asyncio.sleep(0.01)
    assert db.engine.pool.checkedout() == 0
    assert await asyncio.wait_for(task, 3) == ": heartbeat\n\n"
    task = asyncio.create_task(anext(generator))
    await asyncio.sleep(0.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await generator.aclose()
    assert bus.subscriber_count == 0
    assert db.engine.pool.checkedout() == 0


async def test_three_subscribers_identical_trace_and_no_remaining_tasks(env):
    db, bus, stream = env
    baseline = asyncio.all_tasks()
    subscribers = [asyncio.create_task(collect(stream)) for _ in range(3)]
    await wait_subscribers(bus, 3)
    # No bus notification: simulate another worker/process committing events.
    await append(db, message("e:1"), message("run_done", kind="run_done"))
    traces = await asyncio.wait_for(asyncio.gather(*subscribers), 3)
    assert traces[0] == traces[1] == traces[2] and len(traces[0]) == 2
    assert bus.subscriber_count == 0
    assert asyncio.all_tasks() == baseline


async def test_shutdown_wakes_waiters_and_isolates_runs(env):
    _, bus, stream = env
    task = asyncio.create_task(collect(stream))
    await wait_subscribers(bus, 1)
    bus.notify(uuid4())
    await asyncio.sleep(0.001)
    assert not task.done()
    bus.close()
    assert await asyncio.wait_for(task, 3) == []
    assert bus.subscriber_count == 0


async def test_executor_emits_committed_rounds_and_stops_without_duplicates(env):
    db, bus, stream = env
    pipeline, _ = pipeline_for(db)
    executor = executor_for(db, pipeline, Turns(), bus)
    task = asyncio.create_task(collect(stream))
    await wait_subscribers(bus, 1)
    policy = HaltingConfig(max_rounds=2, convergence=False)
    report = await executor.execute(config(), halting=policy, action_risks={})
    frames = await asyncio.wait_for(task, 3)
    rows = await records(db)
    assert [decode(f)["sequence"] for f in frames] == [r.sequence for r in rows]
    for n in (1, 2):
        kinds = [r.kind for r in rows if r.round_number == n]
        assert kinds[0] == "round_started"
        assert kinds.count("action") == kinds.count("event") == 4
        assert kinds.index("metrics") < kinds.index("round_done")
    assert rows[-1].kind == "run_done" and rows[-1].data["status"] == "completed"
    assert report.final_state.round_number == 2
    await executor.execute(config(), halting=policy, action_risks={})
    assert await records(db) == rows
    assert bus.subscriber_count == 0


async def test_error_stop_is_durable_and_has_no_false_round_done(env):
    db, bus, _ = env
    pipeline, _ = pipeline_for(db)
    executor = executor_for(db, pipeline, Turns(failures=1), bus)
    await executor.execute(config(), action_risks={})
    rows = await records(db)
    assert [r.kind for r in rows][-2:] == ["error", "run_done"]
    assert rows[-2].data == {"reason": "error_budget", "code": None, "status": "paused"}
    assert "round_done" not in [r.kind for r in rows]


async def test_belief_changes_share_transaction_and_preserve_private_visibility(env):
    from app.domain.events import Event

    db, _, _ = env
    scope = MemoryScope(run_id=RUN_ID, agent_id="buyer_a")
    event = Event(
        id="belief-change:1",
        actor_id="buyer_a",
        round=1,
        visibility="private",
        summary="The buyer revised its price belief.",
        payload={"belief_id": str(uuid4())},
    )
    async with db.session() as session:
        await MemoryRepository(session, scope).record_belief_event(event)
    assert not await records(db)
    async with db.session() as session:
        await MemoryRepository(session, scope).record_belief_event(event)
        await session.commit()
    [row] = await records(db)
    assert row.kind == "belief_changed"
    assert row.data["visibility"] == "private" and row.data["actor_id"] == "buyer_a"


async def test_api_headers_reconnect_validation_and_terminal_204(env):
    db, bus, stream = env
    await append(
        db, message("e:1", text="hello\nevent: injected"), message("run_done", kind="run_done")
    )
    app = FastAPI()
    app.state.run_stream = stream
    app.include_router(router, prefix="/api/v1")
    register_exception_handlers(app)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        url = f"/api/v1/runs/{RUN_ID}/stream"
        response = await client.get(url)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        assert response.text.count("\nid:") == 1
        response = await client.get(url, headers={"Last-Event-ID": f"{RUN_ID}:1"})
        assert "event: run_done" in response.text and "event: event" not in response.text
        response = await client.get(url, headers={"Last-Event-ID": f"{RUN_ID}:2"})
        assert response.status_code == 204 and not response.content
        for cursor in ("bad", f"{uuid4()}:1", f"{RUN_ID}:99"):
            assert (await client.get(url, headers={"Last-Event-ID": cursor})).status_code == 422
        assert (await client.get(f"/api/v1/runs/{uuid4()}/stream")).status_code == 404
    assert bus.subscriber_count == 0
    with pytest.raises(DomainValidationError):
        await stream.validate(RUN_ID, "bad")


def executor_for(db, pipeline, turns, bus):
    return ExecutionService(
        db,
        pipeline,
        turns,
        BroadcastService(db, pipeline, MemoryService(db, pipeline, embedder=None)),
        bus=bus,
    )


async def test_stream_journal_failure_rolls_back_world_effects(env, monkeypatch):
    from app.domain.referee import initial_state

    from tests.unit.test_broadcast import batch_for
    from tests.unit.test_referee import buy

    db, _, _ = env
    pipeline, _ = pipeline_for(db)
    original = StreamRepository.append

    async def fail_after_insert(repo, messages):
        await original(repo, messages)
        raise RuntimeError("journal write interrupted")

    monkeypatch.setattr(StreamRepository, "append", fail_after_insert)
    batch, schedule = batch_for(("buyer_a", buy()))
    with pytest.raises(RuntimeError):
        await BroadcastService(
            db, pipeline, MemoryService(db, pipeline, embedder=None)
        ).resolve_and_broadcast(batch, schedule)
    assert await RefereeService(db).state(RUN_ID) == initial_state(config())
    assert not await records(db)


async def test_fresh_stream_service_replays_committed_events_without_old_bus(env):
    db, _, _ = env
    await append(db, message("before-restart"), message("run_done", kind="run_done"))
    await db.dispose()
    bus = RunEventBus()
    fresh = RunStreamService(db, bus)
    frames = await collect(fresh)
    assert [decode(f)["key"] for f in frames] == ["before-restart", "run_done"]
    assert bus.subscriber_count == 0
