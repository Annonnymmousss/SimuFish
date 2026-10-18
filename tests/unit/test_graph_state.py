"""Simulation state: reducer semantics, replay safety, and the size budget.

Every assertion here is really about one question — *what happens when LangGraph
runs this node twice?* — because after a crash or a fork, it will.
"""

from __future__ import annotations

import pytest
from app.agents.graph.state import (
    EventRef,
    RunConfig,
    SimState,
    StateUpdate,
    append_unique,
    initial_state,
    merge_metrics,
    monotonic_max,
    state_size_bytes,
    write_once,
)
from langgraph.graph import END, START, StateGraph

CONFIG = RunConfig(
    run_id="11111111-1111-1111-1111-111111111111",
    world_id="22222222-2222-2222-2222-222222222222",
    seed=7,
    max_rounds=15,
    agents=["a1", "a2"],
    models={"persona_turn": "openai/gpt-oss-20b"},
    prompt_versions={"memory.importance": "memory.importance@616c09e6359f"},
    intervention={},
    retrieval_weights={"relevance": 0.35},
)


def event(identifier: str, *, round_number: int = 1, actor: str = "a1") -> EventRef:
    return EventRef(
        id=identifier, round=round_number, actor_id=actor, type="post", visibility="public"
    )


# --------------------------------------------------------------------- reducers


def test_config_is_write_once_and_tolerates_a_replay() -> None:
    """A replayed node writes the same config; that must be accepted, not rejected."""
    assert write_once(None, CONFIG) == CONFIG
    assert write_once(CONFIG, CONFIG) == CONFIG
    assert write_once(CONFIG, None) == CONFIG


def test_changing_the_config_mid_run_is_refused() -> None:
    """Two runs are comparable only if nothing but the intervention differs."""
    drifted = RunConfig(**{**CONFIG, "seed": 8})
    with pytest.raises(ValueError, match="immutable"):
        write_once(CONFIG, drifted)


def test_events_append_in_order() -> None:
    assert [e["id"] for e in append_unique([event("e1")], [event("e2"), event("e3")])] == [
        "e1",
        "e2",
        "e3",
    ]


def test_replaying_a_node_does_not_duplicate_its_events() -> None:
    """The feed is an audit trail, so a replayed round must produce the same one."""
    first = append_unique([], [event("e1"), event("e2")])
    replayed = append_unique(first, [event("e1"), event("e2")])
    assert [e["id"] for e in replayed] == ["e1", "e2"]


def test_events_are_never_removed_or_rewritten() -> None:
    original = append_unique([], [event("e1", actor="a1")])
    # A later write with the same id but different content does not overwrite.
    kept = append_unique(original, [event("e1", actor="IMPOSTOR")])
    assert kept[0]["actor_id"] == "a1"
    assert len(kept) == 1


def test_metrics_merge_per_key() -> None:
    merged = merge_metrics({"adoption": 3.0, "sentiment": 0.2}, {"sentiment": 0.5})
    assert merged == {"adoption": 3.0, "sentiment": 0.5}


def test_metrics_handle_an_empty_side() -> None:
    assert merge_metrics(None, {"a": 1.0}) == {"a": 1.0}
    assert merge_metrics({"a": 1.0}, None) == {"a": 1.0}


def test_the_round_counter_only_moves_forward() -> None:
    assert monotonic_max(3, 4) == 4
    assert monotonic_max(4, 3) == 4, "a replayed node must not rewind the run"
    assert monotonic_max(None, 1) == 1
    assert monotonic_max(5, None) == 5


# ------------------------------------------------------- wired into LangGraph


async def test_langgraph_actually_applies_our_reducers() -> None:
    """Reducers are only real if the framework honours them.

    Two nodes write overlapping events and a lower round; what comes out must be
    the deduplicated feed and the higher round.
    """

    async def scribe(state: SimState) -> StateUpdate:
        return {"events": [event("e1"), event("e2")], "round": 2, "metrics": {"adoption": 1.0}}

    async def late_scribe(state: SimState) -> StateUpdate:
        # Same event again, and an older round: a replay, in effect.
        return {"events": [event("e2"), event("e3")], "round": 1, "metrics": {"sentiment": 0.3}}

    graph = StateGraph(SimState)
    graph.add_node("scribe", scribe)
    graph.add_node("late_scribe", late_scribe)
    graph.add_edge(START, "scribe")
    graph.add_edge("scribe", "late_scribe")
    graph.add_edge("late_scribe", END)

    result = await graph.compile().ainvoke(initial_state(CONFIG))

    assert [e["id"] for e in result["events"]] == ["e1", "e2", "e3"]
    assert result["round"] == 2, "the older round must not win"
    assert result["metrics"] == {"adoption": 1.0, "sentiment": 0.3}
    assert result["config"] == CONFIG


async def test_a_node_returns_only_what_it_owns() -> None:
    """The single-responsibility rule, as a shape: partial updates, never whole state."""

    async def router_node(state: SimState) -> StateUpdate:
        return {"active_agents": ["customer_1", "investor_1"]}

    graph = StateGraph(SimState)
    graph.add_node("schedule", router_node)
    graph.add_edge(START, "schedule")
    graph.add_edge("schedule", END)

    result = await graph.compile().ainvoke(initial_state(CONFIG))
    assert result["active_agents"] == ["customer_1", "investor_1"]
    assert result["events"] == [], "an unrelated channel is untouched"


# ------------------------------------------------------------- the size budget

#: A checkpoint is written after every node, so this is a per-write cost.
MAX_STATE_BYTES = 256 * 1024


def test_a_full_length_run_stays_inside_the_checkpoint_budget() -> None:
    """20 rounds of a 16-agent world, as references rather than content."""
    state = initial_state(CONFIG)
    state["events"] = [
        event(f"e{round_number}_{agent}", round_number=round_number, actor=f"agent_{agent}")
        for round_number in range(1, 21)
        for agent in range(16)
    ]
    state["metrics"] = {f"metric_{index}": float(index) for index in range(12)}
    state["round"] = 20
    state["active_agents"] = [f"agent_{index}" for index in range(6)]

    size = state_size_bytes(state)
    assert len(state["events"]) == 320
    assert size < MAX_STATE_BYTES, f"state is {size:,} bytes, over the {MAX_STATE_BYTES:,} budget"


def test_state_grows_with_event_count_not_event_content() -> None:
    """The guard that matters: a payload in state would scale with prose length.

    An event reference is a fixed size whatever the post said, which is why the
    body lives in Postgres and the graph carries an id.
    """
    small = initial_state(CONFIG)
    small["events"] = [event("e1")]
    baseline = state_size_bytes(small)

    # Nothing in `EventRef` can hold a 10kb post, so this is a type-level guarantee
    # as much as a size one: the only way to grow is to add more references.
    many = initial_state(CONFIG)
    many["events"] = [event(f"e{index}") for index in range(100)]
    assert state_size_bytes(many) < baseline * 120
    assert set(EventRef.__annotations__) == {"id", "round", "actor_id", "type", "visibility"}


def test_the_node_parameter_must_be_named_state() -> None:
    """Documented because it cost a debugging round.

    LangGraph's node protocol is `__call__(self, state: StateT)`, so a node's
    first parameter must be *named* `state`. Name it anything else and the graph
    still runs while `add_node` fails type checking with an unreadable overload
    dump — a mistake only CI would catch. Asserted with `inspect` because a
    non-runtime-checkable Protocol cannot be tested with `isinstance`.
    """
    import inspect

    from langgraph.graph._node import _Node

    expected = [name for name in inspect.signature(_Node.__call__).parameters if name != "self"]
    assert expected == ["state"]

    async def node(state: SimState) -> StateUpdate:
        return {}

    assert list(inspect.signature(node).parameters) == expected
