"""Time travel: a build's history, and forking a second build out of it.

The two things worth proving are that a fork *starts where it was taken from* —
not from the beginning, which is the entire saving — and that the two builds are
then independent. Everything else is bookkeeping.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from app.agents.graph.checkpointer import thread_config
from app.agents.graph.timetravel import fork, history
from app.agents.graph.world_build import initial_build_state
from app.core.errors import NotFoundError
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from tests.unit.test_world_build_graph import (
    HAPPY_SCRIPT,
    SCENARIO,
    graph_for,
    one_build,
    reply,
    rule,
)
from tests.unit.test_world_build_review import decision

#: Enough script for a build plus two forks that re-run rule derivation.
FORKABLE = [*HAPPY_SCRIPT, reply({"rules": [rule("budget")]}), reply({"rules": [rule("legal")]})]


async def built(script: list[Any] | None = None) -> tuple[Any, Any, dict[str, Any]]:
    """A build run to the approval pause, with its graph and saver."""
    saver = InMemorySaver()
    graph, models = graph_for(list(script or FORKABLE), saver=saver)
    config = one_build()
    await graph.ainvoke(initial_build_state(SCENARIO), config=config)
    return graph, saver, {"config": config, "models": models}


def thread_of(config: dict[str, Any]) -> str:
    return str(config["configurable"]["thread_id"])


async def at(graph: Any, config: dict[str, Any], node: str) -> str:
    """The id of the checkpoint that was about to run `node`."""
    refs = await history(graph, thread_of(config))
    return next(ref.id for ref in refs if ref.next_nodes == (node,))


# ------------------------------------------------------------------- the history


async def test_the_history_is_one_checkpoint_per_node_newest_first() -> None:
    graph, _, ctx = await built()

    refs = await history(graph, thread_of(ctx["config"]))

    # Consecutive and descending, ending at the input. Asserted as a shape rather
    # than as literal numbers, which move whenever the pipeline gains a node.
    assert [ref.step for ref in refs] == list(range(len(refs) - 2, -2, -1))
    assert [ref.next_nodes for ref in refs] == [
        ("await_human_approval",),
        ("generate_personas",),
        ("derive_rules",),
        ("resolve_entities",),
        ("extract_relations",),
        ("merge_entities",),
        ("extract_entities",),
        ("__start__",),
    ], "each checkpoint names what it was about to run"
    assert refs[-1].source == "input", "the first one is the input, not a node"
    assert all(ref.source == "loop" for ref in refs[:-1])
    assert all(ref.created_at for ref in refs)


async def test_the_history_can_be_capped() -> None:
    graph, _, ctx = await built()

    everything = await history(graph, thread_of(ctx["config"]))
    refs = await history(graph, thread_of(ctx["config"]), limit=2)

    assert refs == everything[:2], "the newest two, not the oldest"


async def test_a_thread_with_no_history_has_no_checkpoints() -> None:
    graph, _, _ = await built()

    assert await history(graph, uuid4()) == []


# ---------------------------------------------------------------------- forking


async def test_a_fork_starts_at_the_checkpoint_it_was_taken_from() -> None:
    """The point of the whole mechanism: the fork resumes at the node the
    checkpoint was about to run, not at the beginning."""
    graph, saver, ctx = await built()
    source = thread_of(ctx["config"])
    into = uuid4()

    checkpoint_id = await at(graph, ctx["config"], "derive_rules")
    expected = next(ref.step for ref in await history(graph, source) if ref.id == checkpoint_id)
    point = await fork(saver, source=source, checkpoint_id=checkpoint_id, into=into)
    state = await graph.aget_state(thread_config(into))

    assert point.step == expected, "the fork remembers where in the original it began"
    assert state.next == ("derive_rules",)
    assert [entity["name"] for entity in state.values["entities"]] == ["Acme HR", "Beta Payroll"]
    assert state.values["rules"] == [], "which is exactly what has not happened yet"


async def test_a_fork_pays_only_for_the_nodes_after_it() -> None:
    """The arithmetic the comparison engine rests on. Extraction cost three calls
    and is *not* paid for again; only rule derivation runs."""
    graph, saver, ctx = await built()
    models = ctx["models"]["gemini-3.8-flash"]
    assert models.calls == 3

    into = uuid4()
    await fork(
        saver,
        source=thread_of(ctx["config"]),
        checkpoint_id=await at(graph, ctx["config"], "derive_rules"),
        into=into,
    )
    result = await graph.ainvoke(None, config=thread_config(into))

    assert models.calls == 4, "one node re-ran, not the pipeline"
    assert [item["kind"] for item in result["rules"]] == ["budget"]
    assert result["__interrupt__"], "and it stopped at the same pause"


async def test_an_override_is_written_onto_the_forked_state() -> None:
    graph, saver, ctx = await built()
    into = uuid4()

    await fork(
        saver,
        source=thread_of(ctx["config"]),
        checkpoint_id=await at(graph, ctx["config"], "derive_rules"),
        into=into,
        overrides={"scenario": "The same market, at 499 INR per seat."},
    )
    state = await graph.aget_state(thread_config(into))

    assert state.values["scenario"] == "The same market, at 499 INR per seat."
    assert state.next == ("derive_rules",), "the override did not move the starting point"


async def test_a_fork_is_labelled_as_one() -> None:
    graph, saver, ctx = await built()
    into = uuid4()

    checkpoint_id = await at(graph, ctx["config"], "derive_rules")
    expected = next(
        ref.step
        for ref in await history(graph, thread_of(ctx["config"]))
        if ref.id == checkpoint_id
    )
    await fork(saver, source=thread_of(ctx["config"]), checkpoint_id=checkpoint_id, into=into)
    [first] = await history(graph, into)

    assert first.is_fork, "LangGraph's own label for the lineage"
    assert first.step == expected, "and it remembers where in the original it was taken"


async def test_forking_from_a_checkpoint_that_does_not_exist_is_not_found() -> None:
    _, saver, ctx = await built()

    with pytest.raises(NotFoundError, match="does not exist"):
        await fork(saver, source=thread_of(ctx["config"]), checkpoint_id=str(uuid4()), into=uuid4())


# ------------------------------------------------------------------ independence


async def test_the_original_is_untouched_by_the_fork_and_by_what_it_does_next() -> None:
    graph, saver, ctx = await built()
    config = ctx["config"]
    before = dict((await graph.aget_state(config)).values)
    into = uuid4()

    await fork(
        saver,
        source=thread_of(config),
        checkpoint_id=await at(graph, config, "derive_rules"),
        into=into,
        overrides={"scenario": "A different market entirely, at 499 INR."},
    )
    await graph.ainvoke(None, config=thread_config(into))
    await graph.ainvoke(Command(resume=decision()), config=thread_config(into))

    after = await graph.aget_state(config)
    assert after.values["scenario"] == before["scenario"]
    assert after.values["rules"] == before["rules"]
    assert after.values["provenance"] == [], "the fork's approval is not the original's"
    assert after.next == ("await_human_approval",), "and it is still waiting"


async def test_two_forks_from_one_checkpoint_diverge() -> None:
    """The exit criterion, in the small: one history, two futures."""
    graph, saver, ctx = await built()
    checkpoint_id = await at(graph, ctx["config"], "derive_rules")
    outcomes = []

    for _ in range(2):
        into = uuid4()
        await fork(saver, source=thread_of(ctx["config"]), checkpoint_id=checkpoint_id, into=into)
        result = await graph.ainvoke(None, config=thread_config(into))
        outcomes.append([item["kind"] for item in result["rules"]])

    assert outcomes == [["budget"], ["legal"]], "same starting point, different outcomes"


async def test_a_fork_of_a_fork_keeps_its_own_history() -> None:
    graph, saver, ctx = await built()
    first, second = uuid4(), uuid4()

    await fork(
        saver,
        source=thread_of(ctx["config"]),
        checkpoint_id=await at(graph, ctx["config"], "derive_rules"),
        into=first,
    )
    await graph.ainvoke(None, config=thread_config(first))
    await fork(
        saver,
        source=first,
        checkpoint_id=await at(graph, thread_config(first), "await_human_approval"),
        into=second,
    )
    await graph.ainvoke(Command(resume=decision()), config=thread_config(second))

    assert (await graph.aget_state(thread_config(second))).values["status"] == "approved"
    assert (await graph.aget_state(thread_config(first))).next == ("await_human_approval",)


async def test_an_override_lands_on_a_channel_the_old_checkpoint_never_had() -> None:
    """The case a live fork found: a build started before a channel existed.

    Its checkpoint has no version for that channel, and a channel with no version
    does not exist as far as the graph is concerned — so writing the value alone
    was silently discarded, and the fork came back claiming no parentage. The
    override now carries a version with it.
    """
    graph, saver, ctx = await built()
    config = ctx["config"]
    checkpoint_id = await at(graph, config, "derive_rules")

    # Strip the channel from the stored checkpoint, the way a build predating it
    # would have been written.
    pinned = thread_config(thread_of(config), checkpoint_ns="", checkpoint_id=checkpoint_id)
    found = await saver.aget_tuple(pinned)
    assert found is not None
    found.checkpoint["channel_values"].pop("forked_from", None)
    found.checkpoint["channel_versions"].pop("forked_from", None)
    await saver.aput(
        thread_config(thread_of(config), checkpoint_ns=""),
        found.checkpoint,
        found.metadata or {},
        found.checkpoint["channel_versions"],
    )

    into = uuid4()
    await fork(
        saver,
        source=thread_of(config),
        checkpoint_id=checkpoint_id,
        into=into,
        overrides={"forked_from": {"build_id": thread_of(config)}},
    )
    state = await graph.aget_state(thread_config(into))

    assert state.values["forked_from"] == {"build_id": thread_of(config)}
    assert state.next == ("derive_rules",), "and the starting point did not move"
