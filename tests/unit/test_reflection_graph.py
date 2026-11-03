"""The reflection loop: ask, recall, synthesise, write — with a scripted model.

The invariant that matters most here is provenance. A reflection that loses its
sources is an assertion, and Phase 12's report cites findings that cite
reflections that have to cite events. So most of these tests are about what
happens to the citations rather than about the prose.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from app.agents.graph.reflection import (
    build_reflection_graph,
    initial_state,
    recent_for,
)
from app.agents.middleware import LLMPipeline
from app.domain.memory import Memory
from app.memory.reflection import DEPTH_KEY, MAX_DEPTH
from langchain_core.messages import AIMessage

from tests.unit.test_llm_router import build_router

RUN = uuid.uuid4()
MODEL = "gemini-3.5-flash-lite"


def memory(text: str, *, round_number: int = 3, depth: int | None = None) -> Memory:
    provenance: dict[str, object] = {} if depth is None else {DEPTH_KEY: depth}
    return Memory(
        id=uuid.uuid4(),
        run_id=RUN,
        agent_id="buyer_1",
        kind="observation" if depth is None else "reflection",
        text=text,
        importance=6,
        round=round_number,
        provenance=provenance,
        valid_from=round_number,
        dedupe_key=f"key-{uuid.uuid4().hex[:10]}",
    )


def reply(payload: dict[str, Any]) -> AIMessage:
    return AIMessage(content=json.dumps(payload))


def questions(*items: str) -> AIMessage:
    return reply({"questions": list(items)})


def insights(*entries: tuple[str, list[str], int]) -> AIMessage:
    return reply(
        {
            "insights": [
                {"text": text, "cites": cites, "importance": importance}
                for text, cites, importance in entries
            ]
        }
    )


class Recorder:
    """Stands in for the store: records what was asked and what was written."""

    def __init__(self, pool: Sequence[Memory]) -> None:
        self._pool = list(pool)
        self.asked: list[tuple[str, int]] = []
        self.written: list[Memory] = []
        self.links: dict[uuid.UUID, list[uuid.UUID]] = {}
        self.duplicate_of: set[str] = set()

    async def recall(self, question: str, round_number: int) -> list[Memory]:
        self.asked.append((question, round_number))
        return list(self._pool)

    async def write(
        self, memories: Sequence[Memory], links: dict[uuid.UUID, list[uuid.UUID]]
    ) -> list[Memory]:
        stored = [item for item in memories if item.dedupe_key not in self.duplicate_of]
        self.written.extend(stored)
        self.links.update(links)
        return stored


async def run(
    script: list[Any], pool: Sequence[Memory], *, recent: Sequence[Memory] | None = None
) -> tuple[dict[str, Any], Recorder]:
    router, _ = build_router({MODEL: script}, llm_mode="live")
    recorder = Recorder(pool)
    graph = build_reflection_graph(
        LLMPipeline(router), recall=recorder.recall, write=recorder.write
    )
    state = initial_state(
        run_id=RUN,
        scope_agent="buyer_1",
        archetype="smb_buyer",
        round_number=9,
        recent=list(recent if recent is not None else pool),
    )
    return await graph.ainvoke(state), recorder


# -------------------------------------------------------------- the happy path


async def test_the_loop_asks_recalls_synthesises_and_writes() -> None:
    pool = [memory("Beta cut to 1,100."), memory("Beta cut to 900.", round_number=8)]
    tags = [item["tag"] for item in recent_for(pool)]
    script = [
        questions("Is Beta's price falling?", "Can I wait them out?"),
        insights(("Beta concedes about 200 INR when I wait.", [tags[0], tags[1]], 8)),
        insights(("Waiting two rounds has worked twice.", [tags[0]], 7)),
    ]

    final, recorder = await run(script, pool)

    assert len(final["questions"]) == 2
    assert [question for question, _ in recorder.asked] == final["questions"]
    assert len(recorder.written) == 2
    assert all(item.kind == "reflection" for item in recorder.written)


async def test_every_reflection_links_to_every_source_it_cited() -> None:
    """The invariant the whole subphase exists for: a reflection with no sources
    is an assertion, and a report quoting it would quote nothing."""
    pool = [memory("Beta cut to 1,100."), memory("Beta cut to 900.", round_number=8)]
    tags = [item["tag"] for item in recent_for(pool)]
    script = [
        questions("Is Beta's price falling?", "Can I wait?"),
        insights(("Beta concedes when I wait.", [tags[0], tags[1]], 8)),
        insights(("Only one data point so far.", [tags[1]], 4)),
    ]

    _, recorder = await run(script, pool)

    first, second = recorder.written
    assert set(recorder.links[first.id]) == {pool[0].id, pool[1].id}
    assert set(recorder.links[second.id]) == {pool[1].id}
    assert first.provenance["source_memory_ids"] == [str(pool[0].id), str(pool[1].id)]


async def test_the_question_is_stored_with_the_insight() -> None:
    """So the inspector can show what the agent was asking, not just what it
    concluded."""
    pool = [memory("Beta cut to 900.")]
    tag = recent_for(pool)[0]["tag"]
    script = [
        questions("Is Beta's price falling?", "Can I wait?"),
        insights(("Beta is conceding.", [tag], 7)),
        insights(("Waiting works.", [tag], 6)),
    ]

    _, recorder = await run(script, pool)

    assert recorder.written[0].provenance["question"] == "Is Beta's price falling?"


# --------------------------------------------------------------- the citations


async def test_an_insight_citing_a_tag_that_was_never_shown_is_repaired() -> None:
    """The same rule as Phase 4's extraction: the model quotes, the code locates
    the quote. An uncitable claim is worse than a missing one."""
    pool = [memory("Beta cut to 900.")]
    tag = recent_for(pool)[0]["tag"]
    script = [
        questions("Is Beta's price falling?", "Can I wait?"),
        insights(("An invented conclusion.", ["deadbeef"], 7)),
        insights(("Beta is conceding.", [tag], 7)),
        insights(("Waiting works.", [tag], 6)),
    ]

    _, recorder = await run(script, pool)

    assert all("invented" not in item.text for item in recorder.written)
    assert len(recorder.written) == 2


async def test_an_insight_whose_citations_all_vanish_is_dropped_not_stored() -> None:
    """There is deliberately no fallback for synthesis. A degraded insight would
    be an uncitable memory that later rounds retrieve and reason from."""
    pool = [memory("Beta cut to 900.")]
    script = [
        questions("Is Beta's price falling?", "Can I wait?"),
        *[insights(("An invented conclusion.", ["deadbeef"], 7)) for _ in range(4)],
    ]

    with pytest.raises(Exception, match=r"(?i)cites|was not in the memories"):
        await run(script, pool)


# ------------------------------------------------------------------ the depth


async def test_a_reflection_over_observations_is_first_order() -> None:
    pool = [memory("Beta cut to 900.")]
    tag = recent_for(pool)[0]["tag"]
    script = [
        questions("a?", "b?"),
        insights(("First order.", [tag], 7)),
        insights(("Also first order.", [tag], 6)),
    ]

    _, recorder = await run(script, pool)

    assert all(item.provenance[DEPTH_KEY] == 1 for item in recorder.written)


async def test_a_reflection_over_a_reflection_is_second_order() -> None:
    pool = [memory("An earlier insight.", depth=1)]
    tag = recent_for(pool)[0]["tag"]
    script = [
        questions("a?", "b?"),
        insights(("Second order.", [tag], 7)),
        insights(("Also second.", [tag], 6)),
    ]

    _, recorder = await run(script, pool)

    assert all(item.provenance[DEPTH_KEY] == MAX_DEPTH for item in recorder.written)


async def test_a_source_at_the_depth_cap_is_not_retrieved_for_reflection() -> None:
    """The cap is enforced where the sources are gathered, so a third-order
    insight is never synthesised in the first place — which also saves the model
    call that would produce it."""
    capped = memory("A second-order insight.", depth=MAX_DEPTH)
    fresh = memory("Beta cut to 900.")
    script = [
        questions("a?", "b?"),
        insights(("From the fresh one.", [recent_for([fresh])[0]["tag"]], 7)),
        insights(("Likewise, waiting pays off.", [recent_for([fresh])[0]["tag"]], 6)),
    ]

    final, _ = await run(script, [capped, fresh], recent=[capped, fresh])

    for entry in final["recalled"]:
        assert all(item["id"] != str(capped.id) for item in entry["memories"])


# ------------------------------------------------------------- nothing to do


async def test_an_agent_with_no_recent_memories_asks_nothing() -> None:
    """Round one, or an agent that saw nothing. No model call, no insight."""
    final, recorder = await run([], [], recent=[])

    assert final["questions"] == []
    assert recorder.asked == []
    assert recorder.written == []
    assert "nothing recent" in " ".join(final["notes"])


async def test_a_question_that_retrieves_nothing_produces_no_insight() -> None:
    """Rather than an insight about an empty set, which is where invented
    specifics come from."""
    pool: list[Memory] = []
    script = [questions("a?", "b?")]

    final, recorder = await run(script, pool, recent=[memory("Something.")])

    assert final["questions"] == ["a?", "b?"]
    assert recorder.written == []


async def test_a_replayed_reflection_writes_nothing_twice() -> None:
    """The dedupe key covers the agent, the cited sources and the text, so the
    same reflection over the same memories collides with itself."""
    pool = [memory("Beta cut to 900.")]
    tag = recent_for(pool)[0]["tag"]
    script = [
        questions("a?", "b?"),
        insights(("Beta is conceding.", [tag], 7)),
        insights(("Waiting works.", [tag], 6)),
    ]
    router, _ = build_router({MODEL: script}, llm_mode="live")
    recorder = Recorder(pool)
    graph = build_reflection_graph(
        LLMPipeline(router), recall=recorder.recall, write=recorder.write
    )
    state = initial_state(
        run_id=RUN,
        scope_agent="buyer_1",
        archetype="smb_buyer",
        round_number=9,
        recent=pool,
    )

    await graph.ainvoke(state)
    first_keys = {item.dedupe_key for item in recorder.written}
    recorder.duplicate_of = first_keys
    recorder.written.clear()
    router2, _ = build_router({MODEL: script}, llm_mode="live")
    graph2 = build_reflection_graph(
        LLMPipeline(router2), recall=recorder.recall, write=recorder.write
    )
    await graph2.ainvoke(state)

    assert recorder.written == [], "the second pass wrote nothing new"


# ---------------------------------------------------------------- the tagging


def test_tags_are_assigned_once_so_a_citation_resolves_to_what_was_shown() -> None:
    """Generating them twice is how a citation silently points at the wrong
    memory."""
    pool = [memory(f"thing {index}") for index in range(5)]

    first = recent_for(pool)
    again = recent_for(pool)

    assert [item["tag"] for item in first] == [item["tag"] for item in again]
    assert all(item["id"].replace("-", "").startswith(item["tag"]) for item in first)
