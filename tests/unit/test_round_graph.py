"""Fan-out and fan-in: one branch per agent, and one node that waits for them all.

The subject here is scheduling, not simulation. What a turn contains arrives in
Phase 9; what these tests pin down is that the width of the fan-out comes from
the world, that sixteen branches writing at once lose nothing, that the fan-in
runs after the last of them rather than the first, and that nobody but the rate
limiter decides how many calls are in flight.
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any, TypedDict
from uuid import uuid4

import pytest
from app.agents.graph.round import (
    TurnInput,
    agents_for,
    build_round_graph,
    dispatch_turns,
    event_id,
)
from app.agents.graph.state import RunConfig, SimState, StateUpdate, initial_state
from app.agents.middleware import LLMPipeline
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from tests.unit.test_llm_router import build_router

RUN = "33333333-3333-3333-3333-333333333333"


def config(*, agents: int = 3, max_rounds: int = 1, run_id: str = RUN) -> RunConfig:
    return RunConfig(
        run_id=run_id,
        world_id="22222222-2222-2222-2222-222222222222",
        seed=7,
        max_rounds=max_rounds,
        agents=list(agents_for(agents)),
        models={"persona_turn": "openai/gpt-oss-20b"},
        prompt_versions={},
        intervention={},
        retrieval_weights={},
    )


def recording_turn(calls: list[str], *, delay: float = 0.0) -> Any:
    """A turn that records who ran and writes one event and one action."""

    async def turn(state: TurnInput) -> StateUpdate:
        if delay:
            await asyncio.sleep(delay)
        calls.append(state["agent_id"])
        return {
            "events": [
                {
                    "id": event_id(state["run_id"], state["round"], state["agent_id"]),
                    "round": state["round"],
                    "actor_id": state["agent_id"],
                    "type": "action",
                    "visibility": "public",
                }
            ],
            "pending_actions": [
                {
                    "agent_id": state["agent_id"],
                    "round": state["round"],
                    "name": "speak",
                    "args": {},
                    "cites": [],
                }
            ],
        }

    return turn


def graph_for(turn: Any, *, script: dict[str, list[Any]] | None = None) -> Any:
    router, _ = build_router(script or {}, llm_mode="live")
    return build_round_graph(LLMPipeline(router), turn=turn, checkpointer=InMemorySaver())


def reply_turn(intent: str = "Holds the price and watches the incumbent.") -> AIMessage:
    return AIMessage(content=json.dumps({"intent": intent, "visibility": "public"}))


def thread() -> dict[str, Any]:
    return {"configurable": {"thread_id": str(uuid4())}}


# ------------------------------------------------------------------- the fan-out


@pytest.mark.parametrize("agents", [1, 3, 16])
async def test_the_fan_out_is_as_wide_as_the_roster(agents: int) -> None:
    """The branches are a value computed from state, so the code does not have to
    know how many agents a world has."""
    calls: list[str] = []
    graph = graph_for(recording_turn(calls))

    await graph.ainvoke(initial_state(config(agents=agents)), config=thread())

    assert sorted(calls) == sorted(agents_for(agents))


async def test_each_branch_is_handed_only_what_it_needs() -> None:
    state = SimState(**{**initial_state(config(agents=2)), "round": 1, "active_agents": ["a", "b"]})

    sends = dispatch_turns(state)

    assert [send.node for send in sends] == ["agent_turn", "agent_turn"]
    assert [send.arg["agent_id"] for send in sends] == ["a", "b"]
    assert all(send.arg["round"] == 1 for send in sends)
    assert all(send.arg["run_id"] == RUN for send in sends)


async def test_nothing_is_lost_when_every_branch_writes_at_once() -> None:
    """Why these channels have reducers. Sixteen branches write `events` and
    `pending_actions` in the same super-step; a replace-on-write channel would
    refuse, and last-write-wins would keep one of the sixteen."""
    graph = graph_for(recording_turn([]))

    result = await graph.ainvoke(initial_state(config(agents=16)), config=thread())

    assert len(result["events"]) == 16
    assert len(result["pending_actions"]) == 16
    assert len({action["agent_id"] for action in result["pending_actions"]}) == 16


async def test_a_branch_writes_only_the_channels_it_owns_a_slice_of() -> None:
    """`tokens_spent` is absent from a turn on purpose: sixteen branches each
    reporting their own spend, merged by `monotonic_max`, would record the largest
    single turn and call it the round."""
    seen: list[set[str]] = []
    graph = graph_for(recording_turn([]))

    async for step in graph.astream(
        initial_state(config(agents=2)), config=thread(), stream_mode="updates"
    ):
        for node, update in step.items():
            if node == "agent_turn":
                seen.append(set(update))

    assert seen and all(keys == {"events", "pending_actions"} for keys in seen)


# -------------------------------------------------------------------- the fan-in


async def test_the_fan_in_runs_once_after_the_branches_not_once_per_branch() -> None:
    graph = graph_for(recording_turn([]))
    order: list[str] = []

    async for step in graph.astream(
        initial_state(config(agents=5)), config=thread(), stream_mode="updates"
    ):
        order += list(step)

    assert order.count("resolve_round") == 1
    assert order.count("agent_turn") == 5
    assert order.index("resolve_round") > max(
        index for index, node in enumerate(order) if node == "agent_turn"
    ), "the fan-in is last"


async def test_the_fan_in_sees_every_branch_s_work() -> None:
    """What a fan-in is *for*: the only point in a round that can see all of it."""
    graph = graph_for(recording_turn([]))

    result = await graph.ainvoke(initial_state(config(agents=4)), config=thread())

    assert result["metrics"] == {"actions": 4.0, "public_events": 4.0}


async def test_branches_run_concurrently_rather_than_one_after_another() -> None:
    """Ten branches that each wait 50ms finish in well under half a second."""
    graph = graph_for(recording_turn([], delay=0.05))

    loop = asyncio.get_running_loop()
    started = loop.time()
    await graph.ainvoke(initial_state(config(agents=10)), config=thread())
    elapsed = loop.time() - started

    assert elapsed < 0.3, f"ten 50ms turns took {elapsed:.2f}s, which is sequential"


# --------------------------------------------------------------------- the rounds


async def test_rounds_repeat_until_the_configured_limit() -> None:
    calls: list[str] = []
    graph = graph_for(recording_turn(calls))

    result = await graph.ainvoke(initial_state(config(agents=2, max_rounds=3)), config=thread())

    assert result["round"] == 3
    assert result["status"] == "completed"
    assert result["halt_reason"] == "max_rounds"
    assert len(calls) == 6, "two agents, three rounds"
    assert len(result["events"]) == 6


async def test_an_event_id_is_derived_so_a_replayed_round_is_not_a_second_round() -> None:
    """The feed is an audit trail; `append_unique` can only protect it if the id
    is a function of the round rather than a fresh uuid."""
    first = event_id(RUN, 2, "agent_1")

    assert first == event_id(RUN, 2, "agent_1")
    assert first != event_id(RUN, 3, "agent_1")
    assert first != event_id(RUN, 2, "agent_2")


async def test_re_executing_a_round_produces_the_same_feed_not_a_doubled_one() -> None:
    """The claim the reducers exist to support, tested by actually re-running a
    round rather than by trusting the reducers in isolation.

    The graph is rewound to the checkpoint in front of the fan-out and run again,
    which is what a crash between the branches and the fan-in would cause. All
    three turns execute a second time — the call count proves it — and the feed
    is still three events, because the ids are derived from the round.
    """
    calls: list[str] = []
    graph = graph_for(recording_turn(calls))
    where = thread()

    await graph.ainvoke(initial_state(config(agents=3, max_rounds=1)), config=where)
    assert len(calls) == 3

    before_fan_out = None
    async for snapshot in graph.aget_state_history(where):
        if "agent_turn" in snapshot.next:
            before_fan_out = snapshot
            break
    assert before_fan_out is not None
    assert before_fan_out.next == ("agent_turn",) * 3, "the fan-out is in the checkpoint"
    result = await graph.ainvoke(None, config=before_fan_out.config)

    assert len(calls) == 6, "every branch really did run twice"
    assert len(result["events"]) == 3, "the same three, not six"
    assert len(result["pending_actions"]) == 3


# ------------------------------------------------- deferred vs a naive barrier


def _concat(current: list[str] | None, incoming: list[str] | None) -> list[str]:
    return [*(current or []), *(incoming or [])]


class BranchState(TypedDict):
    done: Annotated[list[str], _concat]


def asymmetric_graph(*, defer: bool) -> Any:
    """Two branches of unequal length meeting at one fan-in node.

    This is the shape that tells a deferred fan-in apart from a plain one. With
    branches of equal length — which a `Send` fan-out over one node always has —
    Pregel's super-steps are already a barrier and the two behave identically, so
    testing the choice at all requires the asymmetry a real round will have: an
    agent that reaches for a tool takes more steps than one that does not.
    """

    def step(name: str) -> Any:
        async def node(state: BranchState) -> dict[str, Any]:
            return {"done": [name]}

        return node

    async def fan_in(state: BranchState) -> dict[str, Any]:
        # Records how much it could see, each time it ran.
        return {"done": [f"fan_in({len(state['done'])})"]}

    graph: StateGraph[BranchState, None, BranchState, BranchState] = StateGraph(BranchState)
    for name in ("short", "long_a", "long_b"):
        graph.add_node(name, step(name))
    graph.add_node("fan_in", fan_in, defer=defer)

    graph.add_edge(START, "short")
    graph.add_edge(START, "long_a")
    graph.add_edge("long_a", "long_b")
    graph.add_edge("short", "fan_in")
    graph.add_edge("long_b", "fan_in")
    graph.add_edge("fan_in", END)
    return graph.compile()


async def test_a_plain_fan_in_runs_twice_and_the_first_time_on_partial_work() -> None:
    """The naive barrier, and why it is not one.

    It fires as soon as *its own* incoming edges are satisfied, which happens
    when the short branch lands and the long one is still a node from finishing.
    So it runs on two of the three results, and then runs a second time when the
    rest arrives — by which point its own first output is in the state it reads
    back, which is how a referee ends up counting a round twice.
    """
    result = await asymmetric_graph(defer=False).ainvoke({"done": []})

    assert [item for item in result["done"] if item.startswith("fan_in")] == [
        "fan_in(2)",
        "fan_in(4)",
    ]
    assert result["done"].index("fan_in(2)") < result["done"].index("long_b"), (
        "the first run could not have seen the long branch"
    )


async def test_a_deferred_fan_in_runs_once_with_everything() -> None:
    result = await asymmetric_graph(defer=True).ainvoke({"done": []})

    fan_ins = [item for item in result["done"] if item.startswith("fan_in")]
    assert fan_ins == ["fan_in(3)"], "once, after all three branch nodes"


# ------------------------------------------------------------ the exit criterion


async def test_a_wide_fan_out_is_paced_by_the_rate_limiter_and_never_floods() -> None:
    """The phase's last exit criterion.

    The roadmap says ten branches against a 10-RPM bucket. No model in the
    registry has a 10-RPM limit, so this runs the real thing instead: a full
    16-agent roster over two rounds — 32 calls — against Gemini's 15 RPM. Nothing
    is capped in the graph, so all sixteen calls of a round start at once, queue
    in the model's bucket, and come back without a 429 reaching the caller.

    Asserted on elapsed fake-clock time, because when the calls were *admitted*
    is the only scheduling-independent evidence that they were paced rather than
    lucky: a continuation records the clock whenever the loop resumes it.
    """
    from app.agents.graph.round import default_turn
    from app.llm.registry import MODEL_SPECS, PROVIDER_DEFAULTS

    from tests.unit.test_llm_router import FakeClock

    model = PROVIDER_DEFAULTS["google"]
    spec = MODEL_SPECS[model]
    assert spec.rpm == 15
    clock = FakeClock()
    router, models = build_router(
        {model: [reply_turn()]},
        clock=clock,
        llm_mode="live",
        # One provider for every task, so the whole fan-out shares one bucket.
        llm_provider_override="google",
    )
    pipeline = LLMPipeline(router)
    graph = build_round_graph(pipeline, turn=default_turn(pipeline), checkpointer=InMemorySaver())

    started = clock.now
    result = await asyncio.wait_for(
        graph.ainvoke(initial_state(config(agents=16, max_rounds=2)), config=thread()),
        timeout=30,
    )
    elapsed = clock.now - started

    assert len(result["events"]) == 32, "every branch of both rounds came back"
    assert models[model].calls == 32, "and every one of them reached the model"
    assert result["tokens_spent"] > 0, "the fan-in reconciled the round against the ledger"
    required = (32 - spec.rpm) * 60.0 / spec.rpm  # one burst, then paced
    assert elapsed >= required, f"32 calls took {elapsed:.0f}s, faster than the bucket allows"
