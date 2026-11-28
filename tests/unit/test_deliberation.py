"""Real persona fan-out, completion barriers, scoped prompts and recoverable failures."""

from __future__ import annotations

import asyncio
import json
from uuid import UUID, uuid4

import pytest
import structlog
from app.agents.graph.deliberation import (
    build_deliberation_graph,
    dispatch,
    initial_state,
    merge_results,
)
from app.agents.middleware import LLMPipeline
from app.agents.personas import AgentFactory, RouterPolicy, TurnContext
from app.domain.actions import Wait
from app.domain.deliberation import AgentDeliberation, DeliberationBatch
from app.domain.events import Event
from app.domain.memory import CoreMemory, Memory, MemoryScope
from app.domain.perception import PerceptionSlice
from app.domain.referee import initial_state as referee_state
from app.domain.scheduling import Scheduler, SchedulerAgent, SchedulerConfig
from app.llm.budget import current_context
from app.llm.errors import BudgetExhaustedError, CacheMissError, ProviderUnavailableError
from app.llm.registry import MODEL_SPECS, PROVIDER_DEFAULTS, TASK_MODELS
from app.memory.retrieval import Retrieved
from app.services.deliberation import DeliberationService
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import NodeCancelledError
from structlog.testing import CapturingLogger, LogCapture

from tests.unit.test_llm_router import FakeClock, ScriptedModel, build_router
from tests.unit.test_referee import config as run_config

WAIT = AIMessage(content='{"action":"wait","reason":"Watching visible evidence"}')


def proposal(actor, round_number=1, **kwargs):
    return AgentDeliberation(
        agent_id=actor,
        round_number=round_number,
        proposal=Wait(reason="Watching."),
        source="model",
        **kwargs,
    )


class MemoryHandle:
    def __init__(self, scope, *, failure=None):
        self.scope = scope
        self.failure = failure
        self.requests = []
        self.revised = []
        self.memory = Memory(
            id=uuid4(),
            run_id=scope.run_id,
            agent_id=scope.agent_id,
            kind="observation",
            text=f"MEMORY_ONLY_{scope.agent_id}",
            round=0,
            valid_from=0,
            importance=10,
            dedupe_key="private-test",
            provenance={"actor_id": "seller"},
        )

    async def recall(self, request, *, weights, trust):
        self.requests.append(request)
        await asyncio.sleep(0)
        if self.failure:
            raise self.failure
        return [Retrieved(self.memory, 1)]

    async def core(self):
        return CoreMemory(
            run_id=self.scope.run_id,
            agent_id=self.scope.agent_id,
            block=f"CORE_ONLY_{self.scope.agent_id}",
        )

    async def revise(self, evidence, **kwargs):
        self.revised.extend(evidence)
        return []


def setup(*, size=4, private=True):
    run = run_config()
    profiles = tuple(
        p.model_copy(update={"goals": (f"GOAL_ONLY_{p.agent_id}",)})
        for p in run.world.agent_profiles
    )
    events = (
        tuple(
            Event(
                id=f"private-{p.agent_id}",
                round=0,
                actor_id=p.agent_id,
                visibility="private",
                summary=f"FEED_ONLY_{p.agent_id}",
                payload={"secret": "NEVER_INSPECTOR"},
            )
            for p in profiles
        )
        if private
        else ()
    )
    run = run.model_copy(
        update={
            "world": run.world.model_copy(update={"agent_profiles": profiles}),
            "initial_events": events,
        }
    )
    state = referee_state(run)
    schedule = Scheduler(SchedulerConfig(seed=run.seed, active_set_size=size)).select(
        [SchedulerAgent.from_profile(p) for p in profiles], round_number=1
    )
    return run, state, schedule


def capture_prompts(monkeypatch):
    prompts = {}
    original = ScriptedModel.ainvoke

    async def invoke(self, messages, **kwargs):
        prompts[current_context().agent_id] = "\n".join(str(m.content) for m in messages)
        return await original(self, messages, **kwargs)

    monkeypatch.setattr(ScriptedModel, "ainvoke", invoke)
    return prompts


async def test_send_payload_is_only_branch_identity_and_fan_in_waits_for_all():
    actors = [f"a{i}" for i in range(6)]
    state = initial_state(run_id=UUID(int=1), round_number=1, active_agents=actors)
    sends = dispatch(state)
    assert isinstance(sends, list) and len(sends) == 6
    assert all(set(s.arg) == {"run_id", "agent_id", "round_number"} for s in sends)
    started = set()
    finished = []
    barrier = asyncio.Event()
    others_done = asyncio.Event()

    async def turn(state):
        actor = state["agent_id"]
        started.add(actor)
        if len(started) == 6:
            barrier.set()
        await barrier.wait()  # A graph semaphore would deadlock here.
        if actor == "a0":
            await others_done.wait()
        finished.append(actor)
        if actor != "a0" and len(finished) == 5:
            others_done.set()
        state["agent_id"] = "mutated-local-copy"
        return proposal(actor)

    graph = build_deliberation_graph(turn)
    updates = []

    async def consume():
        async for update in graph.astream(state, stream_mode="updates"):
            if "collect" in update:
                assert len(finished) == 6
            updates.append(update)

    await asyncio.wait_for(consume(), timeout=2)
    collected = [u["collect"] for u in updates if "collect" in u]
    assert len(collected) == 1
    assert [t["agent_id"] for t in collected[0]["batch"]] == actors
    assert finished[-1] == "a0"


async def test_exception_becomes_a_logged_wait_and_does_not_discard_siblings(monkeypatch):
    async def turn(state):
        if state["agent_id"] == "bad":
            raise RuntimeError("PRIVATE ERROR TEXT SHOULD NOT BE LOGGED")
        return proposal(state["agent_id"])

    capture = LogCapture()
    logger = structlog.wrap_logger(CapturingLogger(), processors=[capture])
    monkeypatch.setattr("app.agents.graph.deliberation._log", logger)
    result = await build_deliberation_graph(turn).ainvoke(
        initial_state(run_id=UUID(int=1), round_number=1, active_agents=["good", "bad"])
    )
    logs = capture.entries
    assert result["failed_turns"] == 1
    assert [t["source"] for t in result["batch"]] == ["model", "branch_error"]
    assert all(t["proposal"]["action"] == "wait" for t in result["batch"])
    failed = [entry for entry in logs if entry["event"] == "deliberation.branch_failed"]
    assert len(failed) == 1 and failed[0]["error_code"] == "RuntimeError"
    assert "PRIVATE ERROR TEXT" not in json.dumps(logs)


async def test_budget_signal_collects_siblings_for_the_later_halt_controller():
    async def turn(state):
        if state["agent_id"] == "budget":
            raise BudgetExhaustedError("stop")
        return proposal(state["agent_id"])

    result = await build_deliberation_graph(turn).ainvoke(
        initial_state(run_id=UUID(int=1), round_number=1, active_agents=["ok", "budget"])
    )
    assert len(result["batch"]) == 2 and result["budget_exhausted"]
    assert result["batch"][1]["source"] == "budget_exhausted"


@pytest.mark.parametrize("error", [CacheMissError("missing"), asyncio.CancelledError()])
async def test_strict_replay_and_cancellation_are_not_behavioral_waits(error):
    async def turn(state):
        raise error

    expected_error = (
        NodeCancelledError if isinstance(error, asyncio.CancelledError) else type(error)
    )
    with pytest.raises(expected_error):
        await build_deliberation_graph(turn).ainvoke(
            initial_state(run_id=UUID(int=1), round_number=1, active_agents=["a"])
        )


async def test_wrong_identity_fails_only_that_branch():
    async def turn(state):
        return proposal("someone_else")

    result = await build_deliberation_graph(turn).ainvoke(
        initial_state(run_id=UUID(int=1), round_number=1, active_agents=["a"])
    )
    assert result["batch"][0]["agent_id"] == "a"
    assert result["batch"][0]["source"] == "branch_error"


async def test_empty_active_set_still_collects_once_without_a_turn():
    async def turn(state):
        pytest.fail("no turn should start")

    result = await build_deliberation_graph(turn).ainvoke(
        initial_state(run_id=UUID(int=1), round_number=1, active_agents=[])
    )
    assert result["batch"] == [] and result["failed_turns"] == 0


def test_reducer_deduplicates_replay_but_refuses_changed_results():
    value = proposal("a").model_dump(mode="json")
    current = {"a": value}
    assert merge_results(current, current) == current
    assert merge_results(current, {}) == current
    with pytest.raises(ValueError, match="conflicting"):
        merge_results(current, {"a": {**value, "error_code": "changed"}})


async def test_checkpoint_state_contains_plain_data_and_completed_resume_does_not_repeat():
    calls = []

    async def turn(state):
        calls.append(state["agent_id"])
        return proposal(state["agent_id"])

    graph = build_deliberation_graph(turn, checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "one-run-one-round"}}
    expected = await graph.ainvoke(
        initial_state(run_id=UUID(int=1), round_number=1, active_agents=["a", "b"]), config=cfg
    )
    snapshot = await graph.aget_state(cfg)
    assert json.loads(json.dumps(snapshot.values)) == expected
    assert await graph.ainvoke(None, config=cfg) == expected
    assert calls == ["a", "b"]


async def test_real_personas_only_see_their_own_feed_core_retrieval_and_goals(monkeypatch):
    run, state, schedule = setup()
    router, models = build_router({TASK_MODELS["persona_turn"]: [WAIT]}, llm_mode="live")
    prompts = capture_prompts(monkeypatch)
    handles = {}

    def memory_for(scope):
        handles[scope.agent_id] = MemoryHandle(scope)
        return handles[scope.agent_id]

    original = state.model_dump_json(), run.model_dump_json()
    result = await DeliberationService(LLMPipeline(router), memory_for).deliberate(
        run, state, schedule, action_risks={}
    )
    active = [s.agent_id for s in schedule.selections]
    assert [t.agent_id for t in result.turns] == active
    assert result.failed_turns == 0 and not result.budget_exhausted
    assert set(handles) == set(active) == set(prompts)
    assert models[TASK_MODELS["persona_turn"]].calls == len(active)
    for actor, text in prompts.items():
        for prefix in ("FEED_ONLY_", "MEMORY_ONLY_", "CORE_ONLY_", "GOAL_ONLY_"):
            assert prefix + actor in text
            assert all(
                prefix + other not in text for other in run.world.agent_ids if other != actor
            )
        assert "NEVER_INSPECTOR" not in text
        [recall] = handles[actor].requests
        assert "GOAL_ONLY_" + actor in recall.query
        assert "FEED_ONLY_" not in recall.query
        assert recall.as_of_round == 1
        assert {m.scope for m in handles[actor].revised} == {handles[actor].scope}
    assert (state.model_dump_json(), run.model_dump_json()) == original
    assert DeliberationBatch.model_validate_json(result.model_dump_json()) == result


async def test_retrieval_failure_is_one_wait_and_three_successful_turns():
    run, state, schedule = setup()
    router, models = build_router({TASK_MODELS["persona_turn"]: [WAIT]}, llm_mode="live")
    broken = schedule.selections[0].agent_id

    def memory_for(scope):
        return MemoryHandle(
            scope, failure=RuntimeError("unavailable") if scope.agent_id == broken else None
        )

    result = await DeliberationService(LLMPipeline(router), memory_for).deliberate(
        run, state, schedule, action_risks={}
    )
    assert result.failed_turns == 1
    assert result.turns[0].source == "branch_error"
    assert models[TASK_MODELS["persona_turn"]].calls == 3


async def test_wrong_run_memory_is_refused_before_retrieval_or_model_call():
    run, state, schedule = setup()
    router, models = build_router({}, llm_mode="live")

    def memory_for(scope):
        return MemoryHandle(scope.model_copy(update={"run_id": UUID(int=999)}))

    result = await DeliberationService(LLMPipeline(router), memory_for).deliberate(
        run, state, schedule, action_risks={}
    )
    assert result.failed_turns == 4 and not models
    assert all(t.proposal.action == "wait" for t in result.turns)


async def test_actual_budget_guard_survives_persona_and_sets_batch_signal():
    run, state, schedule = setup()
    router, models = build_router({}, llm_mode="live", run_token_ceiling=1000)
    await router.budget.record(run.run_id, 1000)
    result = await DeliberationService(LLMPipeline(router), MemoryHandle).deliberate(
        run, state, schedule, action_risks={}
    )
    assert result.budget_exhausted and result.failed_turns == 4
    assert all(model.calls == 0 for model in models.values())
    assert {t.source for t in result.turns} == {"budget_exhausted"}


async def test_service_preflight_rejects_wrong_scope_seed_and_impossible_history():
    run, state, schedule = setup()
    router, models = build_router({}, llm_mode="live")
    service = DeliberationService(LLMPipeline(router), MemoryHandle)
    for changed in (
        state.model_copy(update={"run_id": UUID(int=1)}),
        state.model_copy(update={"round_number": 1}),
    ):
        with pytest.raises(ValueError, match="snapshot/schedule"):
            await service.deliberate(run, changed, schedule, action_risks={})
    with pytest.raises(ValueError, match="seed"):
        await service.deliberate(
            run, state, schedule.model_copy(update={"seed": 99}), action_risks={}
        )
    with pytest.raises(ValueError, match="outside"):
        await service.deliberate(run, state, schedule, action_risks={"unknown": {}})
    with pytest.raises(ValueError, match="history"):
        await service.deliberate(
            run, state, schedule, action_risks={}, last_action_rounds={"buyer_a": 1}
        )
    later = state.model_copy(update={"round_number": 1})
    with pytest.raises(ValueError, match="cooldown"):
        await service.deliberate(
            run,
            later,
            schedule.model_copy(update={"round_number": 2}),
            action_risks={},
            last_action_rounds={"buyer_a": 1},
        )
    assert not models


async def test_shared_router_paces_three_runs_without_a_graph_semaphore():
    run, _state, schedule = setup(size=6, private=False)
    clock = FakeClock()
    model = PROVIDER_DEFAULTS["google"]
    router, models = build_router(
        {model: [WAIT]},
        clock=clock,
        llm_mode="live",
        llm_provider_override="google",
        llm_failover=False,
    )
    service = DeliberationService(LLMPipeline(router), MemoryHandle)

    async def one_run(i):
        r = run.model_copy(update={"run_id": UUID(int=900 + i)})
        return await service.deliberate(r, referee_state(r), schedule, action_risks={})

    results = await asyncio.wait_for(asyncio.gather(*(one_run(i) for i in range(3))), timeout=5)
    assert all(len(r.turns) == 6 and r.failed_turns == 0 for r in results)
    assert models[model].calls == 18
    rpm = MODEL_SPECS[model].rpm
    assert rpm is not None and clock.now >= (18 - rpm) * 60 / rpm
    for batch in results:
        assert len(await router.ledger.entries_for_run(batch.request.run_id)) == 6


async def test_persona_rejects_perception_from_another_agent_before_memory_work():
    run, state, _schedule = setup()
    profile = run.world.agent_profiles[0]
    scope = MemoryScope(run_id=run.run_id, agent_id=profile.agent_id)
    memory = MemoryHandle(scope)
    router, _ = build_router({}, llm_mode="live")
    agent = AgentFactory(LLMPipeline(router)).create(profile, memory)
    from app.domain.referee import action_context

    feed = PerceptionSlice(
        scope=scope.model_copy(update={"agent_id": "buyer_b"}),
        round_number=1,
        last_action_round=None,
        recent=(),
    )
    with pytest.raises(ValueError, match="perception"):
        await agent.turn(
            TurnContext(
                round_number=1,
                question="Act?",
                perception=feed,
                validation=action_context(run, state, profile.agent_id, 1),
            )
        )
    assert not memory.requests


@pytest.mark.parametrize(
    "reply, expected",
    [
        (AIMessage(content="malformed"), "fallback"),
        (ProviderUnavailableError("offline"), "provider_error"),
    ],
)
async def test_malformed_and_unavailable_models_are_counted_as_failed_waits(reply, expected):
    run, state, schedule = setup()

    class YieldingClock(FakeClock):
        async def sleep(self, seconds):
            # Yield to concurrent completions and advance past float precision.
            self.advance(max(seconds, 1e-6))
            await asyncio.sleep(0)

    router, _ = build_router(
        {TASK_MODELS["persona_turn"]: [reply]},
        clock=YieldingClock(),
        llm_mode="live",
        llm_failover=False,
    )
    result = await DeliberationService(
        LLMPipeline(router), MemoryHandle, policy=RouterPolicy(max_repairs=0)
    ).deliberate(run, state, schedule, action_risks={})
    assert result.failed_turns == 4
    assert {t.source for t in result.turns} == {expected}
    assert all(t.proposal.action == "wait" and t.error_code for t in result.turns)
