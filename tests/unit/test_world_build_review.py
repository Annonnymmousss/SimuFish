"""The approval interrupt: suspending on a person, and resuming on their answer.

What is being tested here is the *graph* behaviour — that the build stops, that it
comes back where it stopped, that a decision moves it forward, and that the
history of decisions survives a replay. The merge rules those decisions are
subject to are in `test_domain_review.py`.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.agents.graph.world_build import append_by_id
from app.domain.review import PendingReview, Review, ReviewEntry
from langgraph.types import Command

from tests.unit.test_world_build_graph import (
    HAPPY_SCRIPT,
    SCENARIO,
    graph_for,
    one_build,
)

AT = "2026-10-18T09:30:00+00:00"


def decision(
    kind: str = "approve", *, by: str = "jatin", note: str = "", **edits: Any
) -> dict[str, Any]:
    """A resume value, shaped exactly as the service builds one."""
    return Review.model_validate(
        {"decision": kind, "by": by, "at": AT, "note": note, "edits": edits}
    ).model_dump()


async def suspended(script: list[Any] | None = None) -> tuple[Any, dict[str, Any]]:
    """A build run up to the approval pause."""
    graph, _ = graph_for(list(script or HAPPY_SCRIPT))
    config = one_build()
    from app.agents.graph.world_build import initial_build_state

    await graph.ainvoke(initial_build_state(SCENARIO), config=config)
    return graph, config


async def values(graph: Any, config: dict[str, Any]) -> dict[str, Any]:
    return dict((await graph.aget_state(config)).values)


# ------------------------------------------------------------------- suspending


async def test_the_build_stops_at_the_approval_node_and_can_be_asked_what_it_wants() -> None:
    """`interrupt()` is not "return early": the graph is parked at a node, and the
    checkpoint knows which one, so a different process can pick it up."""
    graph, config = await suspended()
    state = await graph.aget_state(config)

    assert state.next == ("await_human_approval",)
    [pending] = state.interrupts
    review = PendingReview.model_validate(pending.value)
    assert review.revision == 1
    assert review.rejected == ()


async def test_the_request_names_the_keys_an_answer_must_use() -> None:
    """Rules are addressed by position, which a reviewer cannot guess — so the
    question carries the keys rather than expecting them to be derived."""
    graph, config = await suspended()
    [pending] = (await graph.aget_state(config)).interrupts
    review = PendingReview.model_validate(pending.value)

    assert review.entity_keys == ("Acme HR", "Beta Payroll")
    assert review.relationship_keys == ("Acme HR|competes_with|Beta Payroll",)
    assert review.rule_keys == ("0", "1")


async def test_a_graph_with_nowhere_to_write_cannot_be_resumed() -> None:
    """Why the service always supplies a checkpointer.

    Uncheckpointed, the graph still *stops* and still reports what it wants —
    which is the trap, because it looks like it worked. There is simply nothing
    to come back to: the same waste `exit` durability buys in 3.3, where a run
    does the work and cannot prove it.
    """
    from app.agents.graph.world_build import build_world_graph, initial_build_state
    from app.agents.middleware import LLMPipeline

    from tests.unit.test_llm_router import build_router

    router, _ = build_router({"gemini-3.8-flash": list(HAPPY_SCRIPT)}, llm_mode="live")
    graph = build_world_graph(LLMPipeline(router))

    result = await graph.ainvoke(initial_build_state(SCENARIO))
    assert result["__interrupt__"], "the models were paid for and the graph paused"

    with pytest.raises(RuntimeError, match="without checkpointer"):
        await graph.ainvoke(Command(resume=decision()))


# --------------------------------------------------------------------- approving


async def test_approving_finishes_the_build_and_records_who_approved_it() -> None:
    graph, config = await suspended()

    result = await graph.ainvoke(
        Command(resume=decision(by="jatin", note="looks right")), config=config
    )

    assert result["status"] == "approved"
    assert (await graph.aget_state(config)).next == (), "the graph ran to the end"
    [entry] = [ReviewEntry.model_validate(item) for item in result["provenance"]]
    assert (entry.id, entry.decision, entry.by, entry.at) == ("rev1", "approve", "jatin", AT)
    assert entry.note == "looks right"
    assert entry.changes == ()


async def test_an_approval_leaves_the_draft_exactly_as_the_model_produced_it() -> None:
    graph, config = await suspended()
    before = await values(graph, config)

    await graph.ainvoke(Command(resume=decision()), config=config)
    after = await values(graph, config)

    assert after["entities"] == before["entities"]
    assert after["relationships"] == before["relationships"]
    assert after["rules"] == before["rules"]


# ---------------------------------------------------------------------- revising


async def test_a_revision_is_merged_and_comes_back_for_another_look() -> None:
    """The reviewer judges what their edits produced, not what they meant them to."""
    graph, config = await suspended()

    await graph.ainvoke(
        Command(resume=decision("revise", entities={"Acme HR": {"confidence": 0.4}})),
        config=config,
    )
    state = await graph.aget_state(config)

    assert state.next == ("await_human_approval",), "a revision does not approve anything"
    assert state.values["entities"][0]["confidence"] == 0.4
    assert state.values["entities"][0]["evidence"], "the field they did not touch survived"
    assert state.values["status"] == "awaiting_approval"
    [pending] = state.interrupts
    assert PendingReview.model_validate(pending.value).revision == 2, "round two"


async def test_rounds_accumulate_rather_than_replacing_each_other() -> None:
    """Two edits in sequence both stick: the second round starts from the first
    round's draft, not from the model's."""
    graph, config = await suspended()

    await graph.ainvoke(
        Command(resume=decision("revise", entities={"Acme HR": {"confidence": 0.4}})),
        config=config,
    )
    await graph.ainvoke(
        Command(resume=decision("revise", entities={"Beta Payroll": {"type": "product"}})),
        config=config,
    )
    result = await graph.ainvoke(Command(resume=decision()), config=config)

    assert result["status"] == "approved"
    assert result["entities"][0]["confidence"] == 0.4, "round one survived round two"
    assert result["entities"][1]["type"] == "product"
    history = [ReviewEntry.model_validate(item) for item in result["provenance"]]
    assert [entry.id for entry in history] == ["rev1", "rev2", "rev3"]
    assert [entry.decision for entry in history] == ["revise", "revise", "approve"]


async def test_a_second_edit_may_correct_the_first_one() -> None:
    graph, config = await suspended()

    for confidence in (0.4, 0.55):
        await graph.ainvoke(
            Command(resume=decision("revise", entities={"Acme HR": {"confidence": confidence}})),
            config=config,
        )
    state = await values(graph, config)

    assert state["entities"][0]["confidence"] == 0.55
    changes = [
        change
        for entry in state["provenance"]
        for change in ReviewEntry.model_validate(entry).changes
    ]
    assert [(change.before, change.after) for change in changes] == [(0.9, 0.4), (0.4, 0.55)]


async def test_a_dropped_entity_is_gone_from_the_approved_world() -> None:
    graph, config = await suspended()

    await graph.ainvoke(
        Command(resume=decision("revise", drop_entities=["Beta Payroll"])), config=config
    )
    result = await graph.ainvoke(Command(resume=decision()), config=config)

    assert [entity["name"] for entity in result["entities"]] == ["Acme HR"]
    assert result["relationships"] == [], "its edge went with it"


# --------------------------------------------------------------------- refusals


async def test_a_refused_round_changes_nothing_and_says_why() -> None:
    graph, config = await suspended()
    before = await values(graph, config)

    await graph.ainvoke(
        Command(resume=decision("revise", entities={"Ghost Corp": {"confidence": 0.1}})),
        config=config,
    )
    state = await graph.aget_state(config)

    assert state.values["entities"] == before["entities"], "nothing was applied"
    assert state.values["rejected"] == ["entity 'Ghost Corp' is not in this draft"]
    assert state.next == ("await_human_approval",), "and it is waiting again"


async def test_the_reasons_come_back_with_the_next_question() -> None:
    """A reviewer finds out why their round was refused by being asked again."""
    graph, config = await suspended()

    await graph.ainvoke(
        Command(resume=decision("revise", drop_rules=["9"])),
        config=config,
    )
    [pending] = (await graph.aget_state(config)).interrupts

    review = PendingReview.model_validate(pending.value)
    assert review.rejected == ("rule '9' is not in this draft",)
    assert review.revision == 2


async def test_a_refused_round_is_still_in_the_history() -> None:
    """An audit trail that hides refused attempts is a worse audit trail."""
    graph, config = await suspended()

    await graph.ainvoke(
        Command(resume=decision("approve", entities={"Ghost Corp": {}})), config=config
    )
    state = await values(graph, config)

    [entry] = [ReviewEntry.model_validate(item) for item in state["provenance"]]
    assert entry.decision == "approve", "what they asked for is recorded"
    assert entry.rejections == ("entity 'Ghost Corp' is not in this draft",)
    assert entry.changes == ()
    assert state["status"] == "awaiting_approval", "but it did not approve anything"


async def test_a_refusal_clears_once_a_round_is_applied() -> None:
    graph, config = await suspended()

    await graph.ainvoke(Command(resume=decision("revise", drop_rules=["9"])), config=config)
    await graph.ainvoke(
        Command(resume=decision("revise", entities={"Acme HR": {"confidence": 0.4}})),
        config=config,
    )
    [pending] = (await graph.aget_state(config)).interrupts

    assert PendingReview.model_validate(pending.value).rejected == ()


async def test_a_malformed_decision_is_refused_at_the_edge_of_the_graph() -> None:
    """A resume value comes from outside and is checkpointed before any node sees
    it, so a malformed one would otherwise be replayed on every recovery."""
    graph, config = await suspended()

    with pytest.raises(ValueError, match="decision"):
        await graph.ainvoke(
            Command(resume={"decision": "delete", "by": "x", "at": AT}), config=config
        )


# ------------------------------------------------------------------ replay safety


async def test_the_decision_is_cleared_once_it_has_been_applied() -> None:
    """So a replay of the applying node cannot find a second decision to act on."""
    graph, config = await suspended()

    await graph.ainvoke(Command(resume=decision()), config=config)

    assert (await values(graph, config))["review"] is None


def test_a_replayed_entry_does_not_double_the_history() -> None:
    """Entry ids come from position in the history, so the write a replayed node
    makes is byte-identical to the one it made the first time — and drops out."""
    entry = ReviewEntry(id="rev1", decision="approve", by="jatin", at=AT).model_dump()

    assert append_by_id([entry], [entry]) == [entry]
    assert len(append_by_id([entry], [{**entry, "id": "rev2"}])) == 2


async def test_the_history_is_serialisable_without_a_type_allowlist() -> None:
    """The reason provenance is stored as dicts: LangGraph will refuse
    unregistered types from checkpoints, and this channel is written every round."""
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

    graph, config = await suspended()
    await graph.ainvoke(
        Command(resume=decision("revise", drop_entities=["Beta Payroll"])), config=config
    )
    state = await values(graph, config)

    serializer = JsonPlusSerializer(allowed_msgpack_modules=None)
    restored = serializer.loads_typed(serializer.dumps_typed(state["provenance"]))

    assert [entry["id"] for entry in restored] == ["rev1"]
    assert all(isinstance(entry, dict) for entry in restored)
