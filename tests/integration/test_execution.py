"""Real Postgres execution receipts, stop persistence and actual router budget signals."""

import asyncio
import json

import pytest
from app.domain.actions import Wait
from app.domain.deliberation import AgentDeliberation, DeliberationBatch
from app.domain.halting import ExecutionReport, HaltingConfig
from app.domain.referee import RoundRequest, Submission
from app.domain.scheduling import SchedulerConfig
from app.infra.db import Database
from app.llm.budget import BudgetGuard
from app.llm.errors import BudgetExhaustedError, CacheMissError
from app.services.broadcast import BroadcastService
from app.services.deliberation import DeliberationService
from app.services.execution import ExecutionInProgress, ExecutionService
from app.services.memory import MemoryService
from app.services.personas import ScopedPersonaMemory
from app.services.referee import RefereeService, RoundConflict
from langchain_core.messages import AIMessage

from tests.integration.test_belief_revision import ConstantEmbedder
from tests.integration.test_broadcast import Probe, pipeline_for
from tests.unit.test_broadcast import entry
from tests.unit.test_referee import RUN_ID, config


class Turns:
    def __init__(self, *, failures=0, source="provider_error", hold=None, error=None):
        self.failures, self.source, self.hold, self.error = failures, source, hold, error
        self.calls = []
        self.started = asyncio.Event()

    async def deliberate(self, run, state, schedule, **kwargs):
        self.calls.append((state, schedule, kwargs))
        self.started.set()
        if self.hold:
            await self.hold.wait()
        if self.error:
            raise self.error
        turns = tuple(
            AgentDeliberation(
                agent_id=s.agent_id,
                round_number=schedule.round_number,
                proposal=Wait(reason="Watching"),
                source=self.source if i < self.failures else "model",
            )
            for i, s in enumerate(schedule.selections)
        )
        return DeliberationBatch(
            request=RoundRequest(
                run_id=run.run_id,
                round_number=schedule.round_number,
                actions=tuple(Submission(agent_id=t.agent_id, action=t.proposal) for t in turns),
            ),
            turns=turns,
        )


@pytest.fixture
async def env(database):
    db = Database(database.database_url, pool_size=5)
    pipeline, models = pipeline_for(db)
    memory = MemoryService(db, pipeline, embedder=None)
    try:
        yield db, pipeline, models, memory
    finally:
        await db.dispose()


def service(env, turns, *, memory=None):
    db, pipeline, _, writer = env
    return ExecutionService(db, pipeline, turns, BroadcastService(db, pipeline, memory or writer))


async def test_max_rounds_histories_report_and_no_implicit_restart(env):
    turns = Turns()
    executor = service(env, turns)
    policy = HaltingConfig(max_rounds=5, convergence=False)
    report = await executor.execute(config(), halting=policy, action_risks={})
    assert report.execution.status == "completed" and report.execution.reason == "max_rounds"
    assert len(report.trace) == report.final_state.round_number == 5
    assert all(r.memory_status == "complete" for r in report.trace)
    assert ExecutionReport.model_validate_json(report.model_dump_json()) == report
    for i, (state, schedule, kwargs) in enumerate(turns.calls):
        assert state.round_number == i
        if i:
            previous = report.trace[i - 1].snapshot
            assert kwargs["last_action_rounds"] == previous.last_action_rounds
            assert all(
                s.waited_rounds == i + 1 - previous.last_selected_rounds.get(s.agent_id, 0)
                for s in schedule.selections
            )
    fresh = service(env, Turns(error=AssertionError("must not run")))
    assert await fresh.execute(config(), halting=policy, action_risks={}) == report
    with pytest.raises(RoundConflict):
        await fresh.execute(config(), halting=HaltingConfig(max_rounds=6), action_risks={})


@pytest.mark.parametrize(
    ("failures", "size", "paused"), [(1, 4, True), (1, 5, False), (2, 6, True)]
)
async def test_error_budget_pause_and_exact_twenty_percent(env, failures, size, paused):
    turns = Turns(failures=failures)
    executor = service(env, turns)
    report = await executor.execute(
        config(),
        halting=HaltingConfig(max_rounds=1),
        scheduler=SchedulerConfig(active_set_size=size, seed=5),
        action_risks={},
    )
    assert report.execution.status == ("paused" if paused else "completed")
    assert report.execution.reason == ("error_budget" if paused else "max_rounds")
    assert report.trace[0].memory_status == ("pending" if paused else "complete")
    assert report.trace[0].snapshot.metrics.round_failed_turns == failures
    assert await service(env, Turns()).report(RUN_ID) == report


async def test_budget_batch_commits_safe_outcomes_without_memory_calls(env):
    db, _pipeline, models, memory = env
    probe = Probe(db, memory)
    report = await service(env, Turns(failures=1, source="budget_exhausted"), memory=probe).execute(
        config(), action_risks={}
    )
    assert report.execution.reason == "budget_exhausted" and report.execution.status == "stopped"
    assert report.final_state.round_number == 1 and report.trace[0].memory_status == "pending"
    assert probe.calls == 0 and not models
    assert len(report.trace[0].snapshot.turns) == 4


async def test_budget_before_first_batch_has_zero_round_report(env):
    report = await service(env, Turns(error=BudgetExhaustedError("stop"))).execute(
        config(), action_risks={}
    )
    assert report.execution.reason == "budget_exhausted"
    assert report.trace == () and report.final_state == report.initial_state
    assert report.final_state.round_number == 0
    assert await service(env, Turns()).report(RUN_ID) == report


async def test_budget_during_memory_keeps_committed_trace_pending(env):
    class ExhaustedMemory:
        async def write_round(self, **kwargs):
            raise BudgetExhaustedError("memory budget")

    report = await service(env, Turns(), memory=ExhaustedMemory()).execute(
        config(), action_risks={}
    )
    assert report.execution.reason == "budget_exhausted"
    assert report.final_state.round_number == 1
    assert report.trace[0].memory_status == "pending"
    assert report.trace[0].error_code == "BudgetExhaustedError"
    assert report.final_state == await RefereeService(env[0]).state(RUN_ID)


async def test_delivery_failure_pauses_with_safe_error_code(env):
    db, _, _, memory = env
    probe = Probe(db, memory, fail_before=True)
    report = await service(env, Turns(), memory=probe).execute(config(), action_risks={})
    assert report.execution.status == "paused" and report.execution.reason == "delivery_error"
    assert report.execution.error_code == "RuntimeError"
    assert report.trace[0].memory_status == "pending"


async def test_concurrent_executor_is_rejected_and_cancellation_remains_explicit(env):
    hold = asyncio.Event()
    turns = Turns(hold=hold)
    executor = service(env, turns)
    task = asyncio.create_task(executor.execute(config(), action_risks={}))
    try:
        await asyncio.wait_for(turns.started.wait(), timeout=5)
        with pytest.raises(ExecutionInProgress):
            await service(env, Turns()).execute(config(), action_risks={})
        report = await executor.report(RUN_ID)
        assert report.execution.status == "running" and not report.trace
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_replay_miss_is_not_relabelled_as_a_budget_stop(env):
    with pytest.raises(CacheMissError):
        await service(env, Turns(error=CacheMissError("missing"))).execute(
            config(), action_risks={}
        )
    assert (await service(env, Turns()).report(RUN_ID)).execution.reason is None


@pytest.mark.parametrize("seeded", [False, True])
async def test_tiny_actual_budget_through_personas_and_postgres(env, seeded):
    db, _, _, _ = env
    pipeline, models = pipeline_for(
        db, AIMessage(content=json.dumps(Wait(reason="Observe").model_dump(mode="json")))
    )
    pipeline.router._budget = BudgetGuard(pipeline.router.ledger, ceiling=1)
    if seeded:
        await pipeline.router.ledger.record(entry())
    embedder = ConstantEmbedder()
    turns = DeliberationService(
        pipeline, lambda scope: ScopedPersonaMemory(db, pipeline, embedder, scope)
    )
    executor = ExecutionService(
        db,
        pipeline,
        turns,
        BroadcastService(db, pipeline, MemoryService(db, pipeline, embedder=None)),
    )
    report = await executor.execute(config(), action_risks={})
    assert report.execution.reason == "budget_exhausted"
    assert report.final_state.round_number == 1
    if seeded:
        assert report.trace[0].memory_status == "pending"
        assert all(t.source == "budget_exhausted" for t in report.trace[0].snapshot.turns)
    assert report.usage.billable_tokens > 0
    calls = sum(m.calls for m in models.values())
    assert calls == 0 if seeded else 1 <= calls <= 4
    fresh_pipeline, _ = pipeline_for(db)
    fresh = ExecutionService(
        db,
        fresh_pipeline,
        turns,
        BroadcastService(db, fresh_pipeline, MemoryService(db, fresh_pipeline, embedder=None)),
    )
    assert await fresh.report(RUN_ID) == report


async def test_stable_rounds_converge_after_whole_roster_participates(env):
    run = config()
    profiles = tuple(
        p.model_copy(update={"traits": {**p.traits, "patience": 0}})
        for p in run.world.agent_profiles
    )
    run = run.model_copy(
        update={"world": run.world.model_copy(update={"agent_profiles": profiles})}
    )
    turns = Turns()
    report = await service(env, turns).execute(run, action_risks={})
    assert report.execution.reason == "convergence"
    assert report.execution.status == "completed" and len(report.trace) == 3
    assert {s.agent_id for r in report.trace for s in r.snapshot.schedule.selections} == set(
        run.world.agent_ids
    )
    assert all(r.memory_status == "complete" for r in report.trace)


async def test_actual_memory_budget_refusal_preserves_public_events(env):
    from app.domain.actions import Post

    class Publishing(Turns):
        async def deliberate(self, run, state, schedule, **kwargs):
            batch = await super().deliberate(run, state, schedule, **kwargs)
            turns = tuple(
                t.model_copy(
                    update={
                        "proposal": Post(
                            reason="Announce", content="A public market update for observers."
                        )
                    }
                )
                for t in batch.turns
            )
            return DeliberationBatch(
                request=RoundRequest(
                    run_id=run.run_id,
                    round_number=schedule.round_number,
                    actions=tuple(
                        Submission(agent_id=t.agent_id, action=t.proposal) for t in turns
                    ),
                ),
                turns=turns,
            )

    db, pipeline, models, _ = env
    await pipeline.router.ledger.record(entry())
    pipeline.router._budget = BudgetGuard(pipeline.router.ledger, ceiling=1)
    report = await service(env, Publishing()).execute(config(), action_risks={})
    assert report.execution.reason == "budget_exhausted"
    assert report.execution.error_code == "BudgetExhaustedError"
    assert report.trace[0].memory_status == "pending"
    assert any(e.visibility == "public" and e.round == 1 for e in report.final_state.events)
    assert report.final_state == await RefereeService(db).state(RUN_ID)
    assert not models
