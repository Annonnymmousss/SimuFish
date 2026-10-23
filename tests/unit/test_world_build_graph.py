"""The world-build graph: routing, resolution, caching and node boundaries."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest
from app.agents.graph.checkpointer import thread_config
from app.agents.graph.world_build import (
    WorldBuildState,
    build_world_graph,
    initial_build_state,
    needs_clarification,
)
from app.agents.middleware import LLMPipeline
from app.domain.world import Entity
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from tests.unit.test_llm_router import ScriptedModel, build_router

SCENARIO = "A new AI HR-tech startup enters the Indian SMB market at 999 INR per seat."


def entity(
    name: str,
    *,
    confidence: float = 0.9,
    kind: str = "company",
    evidence: str = "enters the Indian SMB market",
) -> dict[str, Any]:
    return {
        "name": name,
        "type": kind,
        "summary": f"{name} takes part in this market.",
        "confidence": confidence,
        "evidence": evidence,
    }


def relationship(
    source: str, target: str, kind: str = "competes_with", evidence: str = "Indian SMB market"
) -> dict[str, Any]:
    return {
        "source": source,
        "target": target,
        "type": kind,
        "strength": 0.7,
        "confidence": 0.8,
        # Quoted from SCENARIO: evidence is located in the source now, and an
        # item whose quote is not there is dropped.
        "evidence": evidence,
        "note": "",
    }


def rule(
    kind: str = "pricing", enforced_by: str = "code", evidence: str = "999 INR per seat"
) -> dict[str, Any]:
    return {
        "kind": kind,
        "statement": "Seats cannot be sold below 999 INR.",
        "enforced_by": enforced_by,
        "confidence": 0.8,
        "evidence": evidence,
    }


def reply(payload: dict[str, Any]) -> AIMessage:
    return AIMessage(content=json.dumps(payload))


def graph_for(
    script: list[Any],
    *,
    cache: bool = False,
    saver: InMemorySaver | None = None,
    chunk_tokens: int = 10_000,
) -> tuple[Any, dict[str, ScriptedModel]]:
    """A compiled graph over a scripted model. All four nodes share one task.

    Always checkpointed: the graph suspends for human approval, and suspending
    means writing down where it got to, so a graph with nowhere to write cannot
    pause. In-memory here; Postgres in the integration tests. Pass `saver` when a
    test needs to reach the checkpoints itself, as forking does.
    """
    router, models = build_router({"gemini-3.8-flash": script}, llm_mode="live")
    graph = build_world_graph(
        LLMPipeline(router),
        cache_extraction=cache,
        checkpointer=saver or InMemorySaver(),
        # Generous by default, so a scenario is one chunk and one call, which is
        # what most of these tests are about. The fan-out tests set it small.
        chunk_tokens=chunk_tokens,
    )
    return graph, models


def one_build() -> dict[str, Any]:
    """A fresh thread, so one test's build cannot see another's."""
    return thread_config(uuid4())


HAPPY_SCRIPT = [
    reply({"entities": [entity("Acme HR"), entity("Beta Payroll")]}),
    reply({"relationships": [relationship("Acme HR", "Beta Payroll")]}),
    reply({"rules": [rule(), rule("legal", "llm")]}),
]


# ------------------------------------------------------------------ the pipeline


async def test_a_scenario_becomes_entities_relationships_and_rules() -> None:
    graph, _ = graph_for(HAPPY_SCRIPT)
    config = one_build()
    result = await graph.ainvoke(initial_build_state(SCENARIO), config=config)

    assert [e["name"] for e in result["entities"]] == ["Acme HR", "Beta Payroll"]
    assert len(result["relationships"]) == 1
    assert [r["kind"] for r in result["rules"]] == ["pricing", "legal"]
    # The pipeline does not run to completion: it stops on a person.
    assert result["__interrupt__"], "a world is never used unreviewed"
    assert (await graph.aget_state(config)).next == ("await_human_approval",)


async def test_each_node_writes_only_what_it_owns() -> None:
    """The single-responsibility rule, visible in the state after each step."""
    graph, _ = graph_for(HAPPY_SCRIPT)
    seen: list[tuple[str, set[str]]] = []

    async for step in graph.astream(
        initial_build_state(SCENARIO), config=one_build(), stream_mode="updates"
    ):
        for node, update in step.items():
            seen.append((node, set(update) if isinstance(update, dict) else set()))

    by_node = dict(seen)
    # A fan-out branch writes to the staging channel, never to the draft world.
    assert by_node["extract_entities"] == {"extracted", "uncited"}
    assert by_node["merge_entities"] == {"entities", "extracted", "status"}
    assert by_node["extract_relations"] == {"relationships", "uncited"}
    assert by_node["resolve_entities"] == {"entities", "relationships", "merges"}
    assert by_node["derive_rules"] == {"rules", "uncited"}
    # The approval node writes nothing on the way in — it suspends instead. What
    # it and `apply_review` write once a human answers is in
    # `test_world_build_review.py`.
    assert "await_human_approval" not in by_node


# -------------------------------------------------------------- the conditional


@pytest.mark.parametrize(
    ("confidences", "expected"),
    [
        ([0.9, 0.8], "extract_relations"),
        ([0.9, 0.3], "extract_relations"),
        ([0.3, 0.2, 0.9], "request_clarification"),
        ([], "request_clarification"),
    ],
    ids=["all-confident", "one-weak", "mostly-weak", "nothing-extracted"],
)
def test_routing_depends_on_extraction_quality(confidences: list[float], expected: str) -> None:
    state = WorldBuildState(
        scenario_id="",
        scenario=SCENARIO,
        documents=[],
        extracted=[],
        uncited=[],
        entities=[
            entity_model(index, score).model_dump() for index, score in enumerate(confidences)
        ],
        relationships=[],
        rules=[],
        merges=[],
        status="extracting",
        provenance=[],
    )
    assert needs_clarification(state) == expected


def entity_model(index: int, confidence: float) -> Entity:
    return Entity(
        name=f"Entity {index}",
        type="company",
        summary="A participant in the market.",
        confidence=confidence,
        evidence="market",
    )


async def test_a_thin_scenario_stops_and_names_what_is_unclear() -> None:
    """A world built on a guess is worse than no world: everything downstream trusts it."""
    graph, models = graph_for(
        [reply({"entities": [entity("Vague Co", confidence=0.2, evidence="about a market")]})]
    )
    result = await graph.ainvoke(
        initial_build_state("Something about a market."), config=one_build()
    )

    assert result["status"] == "needs_clarification"
    assert result["unclear"] == ["Vague Co"]
    assert result["rules"] == [], "no rules were invented on top of it"
    assert models["gemini-3.8-flash"].calls == 1, "the pipeline stopped after extraction"


async def test_extracting_nothing_asks_rather_than_proceeding() -> None:
    graph, _ = graph_for([reply({"entities": []})])
    result = await graph.ainvoke(initial_build_state("..."), config=one_build())
    assert result["status"] == "needs_clarification"
    assert result["unclear"] == ["(nothing extracted)"]


# ---------------------------------------------------------------- resolution


async def test_duplicate_spellings_fold_into_one_entity() -> None:
    graph, _ = graph_for(
        [
            reply(
                {
                    "entities": [
                        entity("Acme Inc.", confidence=0.7),
                        entity("ACME", confidence=0.95),
                        entity("Beta Payroll"),
                    ]
                }
            ),
            reply({"relationships": [relationship("Acme Inc.", "Beta Payroll")]}),
            reply({"rules": []}),
        ]
    )
    result = await graph.ainvoke(initial_build_state(SCENARIO), config=one_build())

    names = [e["name"] for e in result["entities"]]
    assert names == ["ACME", "Beta Payroll"], "the most confident spelling survives"
    [merge] = result["merges"]
    assert (merge["survivor"], merge["rule"]) == ("ACME", "normalised")
    assert [folded["name"] for folded in merge["folded"]] == ["Acme Inc."]
    assert merge["folded"][0]["evidence"], "folded whole, so the merge can be undone"
    # The relationship was repointed onto the surviving name.
    assert result["relationships"][0]["source"] == "ACME"


async def test_a_relationship_that_folds_onto_itself_is_dropped() -> None:
    """Merging two names can turn an edge into a self-loop, which means nothing."""
    graph, _ = graph_for(
        [
            reply({"entities": [entity("Acme Inc."), entity("Acme Corporation")]}),
            reply({"relationships": [relationship("Acme Inc.", "Acme Corporation")]}),
            reply({"rules": []}),
        ]
    )
    result = await graph.ainvoke(initial_build_state(SCENARIO), config=one_build())

    assert len(result["entities"]) == 1
    assert result["relationships"] == []


async def test_a_relationship_naming_an_unknown_entity_is_repaired() -> None:
    """Gate 2 in the graph: the model may not invent nodes by naming them in edges."""
    graph, models = graph_for(
        [
            reply({"entities": [entity("Acme HR"), entity("Beta Payroll")]}),
            reply({"relationships": [relationship("Acme HR", "Ghost Corp")]}),
            reply({"relationships": [relationship("Acme HR", "Beta Payroll")]}),
            reply({"rules": []}),
        ]
    )
    result = await graph.ainvoke(initial_build_state(SCENARIO), config=one_build())

    assert [r["target"] for r in result["relationships"]] == ["Beta Payroll"]
    assert models["gemini-3.8-flash"].calls == 4, "one call was a repair"


# -------------------------------------------------------------------- caching


async def test_caching_skips_extraction_on_an_identical_rerun() -> None:
    """What node caching buys: iterating on later nodes without paying for extraction.

    The script supplies replies for three calls on the first run and only the two
    downstream calls on the second, so an uncached extraction would run the
    script dry and fail — the call count is the assertion.
    """
    entities, relations, rules = HAPPY_SCRIPT
    graph, models = graph_for([entities, relations, rules, relations, rules], cache=True)
    state = initial_build_state(SCENARIO)

    # Two separate builds of the same scenario, so the second starts at START
    # rather than resuming the first one's pending interrupt. The node cache
    # belongs to the compiled graph, so it spans both.
    first = await graph.ainvoke(state, config=one_build())
    assert models["gemini-3.8-flash"].calls == 3

    second = await graph.ainvoke(state, config=one_build())

    assert models["gemini-3.8-flash"].calls == 5, "extraction ran again"
    assert first["entities"] == second["entities"]
    assert second["__interrupt__"], "and the second build reached the same pause"


async def test_caching_is_off_by_default() -> None:
    """Production builds must re-read the scenario: it may have been edited."""
    graph, models = graph_for(HAPPY_SCRIPT * 2)
    state = initial_build_state(SCENARIO)

    await graph.ainvoke(state, config=one_build())
    first = models["gemini-3.8-flash"].calls
    await graph.ainvoke(state, config=one_build())

    assert models["gemini-3.8-flash"].calls == first * 2


def test_the_graph_shape_is_what_the_docstring_claims() -> None:
    graph, _ = graph_for([])
    drawn = graph.get_graph()
    nodes = {node.id for node in drawn.nodes.values()}

    assert {
        "extract_entities",
        "extract_relations",
        "resolve_entities",
        "derive_rules",
        "merge_entities",
        "request_clarification",
        "await_human_approval",
        "apply_review",
    } <= nodes


def test_state_is_serialisable_without_a_type_allowlist() -> None:
    """Locks the reason state holds plain data rather than Pydantic instances.

    LangGraph serialises state on every node and warns that unregistered types
    will be refused in a future version. Keeping state msgpack-native means
    3.3's Postgres checkpointer needs no serializer allowlist to maintain.
    """
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

    state = initial_build_state(SCENARIO)
    state["entities"] = [entity("Acme HR")]
    state["relationships"] = [relationship("Acme HR", "Beta Payroll")]
    state["rules"] = [rule()]

    # `allowed_msgpack_modules=None` is the strict future default: no custom types.
    serializer = JsonPlusSerializer(allowed_msgpack_modules=None)
    restored = serializer.loads_typed(serializer.dumps_typed(state))

    assert restored == state
    assert all(isinstance(item, dict) for item in restored["entities"])


# ------------------------------------------------------- chunks and provenance


LONG_SCENARIO = "\n\n".join(
    [
        "Acme HR enters the Indian SMB market at 999 INR per seat.",
        "Beta Payroll has defended the Indian SMB market for a decade.",
        "Payroll data in the Indian SMB market must stay inside India.",
    ]
)
#: A phrase in every paragraph, so one scripted reply is valid in every chunk.
#: The branches run concurrently and share one scripted model, so a script whose
#: replies differ would hand a chunk evidence from a different chunk — and the
#: test would fail for a reason that has nothing to do with the code.
SHARED_QUOTE = "the Indian SMB market"


async def test_extraction_fans_out_one_branch_per_chunk() -> None:
    """The width of the fan-out is how much the user pasted, which is exactly the
    sort of thing that cannot be drawn as a fixed graph."""
    found = reply({"entities": [entity("Acme HR", evidence=SHARED_QUOTE)]})
    graph, models = graph_for(
        [found, found, found, reply({"relationships": []}), reply({"rules": []})],
        chunk_tokens=16,
    )

    result = await graph.ainvoke(initial_build_state(LONG_SCENARIO), config=one_build())

    # Three paragraphs, one chunk each at this budget: three extraction calls,
    # then one for relations and one for rules.
    assert models["gemini-3.8-flash"].calls == 5
    [acme] = result["entities"]
    assert len(acme["provenance"]) == 3, "one entity, found in all three chunks"
    assert {where["chunk"] for where in acme["provenance"]} == {0, 1, 2}
    for where in acme["provenance"]:
        assert LONG_SCENARIO[where["start"] : where["end"]] == SHARED_QUOTE


async def test_every_extracted_item_knows_where_it_came_from() -> None:
    graph, _ = graph_for(HAPPY_SCRIPT)

    result = await graph.ainvoke(initial_build_state(SCENARIO), config=one_build())

    for item in [*result["entities"], *result["relationships"], *result["rules"]]:
        [where] = item["provenance"]
        assert where["doc"] == "scenario"
        assert SCENARIO[where["start"] : where["end"]] == item["evidence"], (
            "the span reads back as the quote it claims to be"
        )


async def test_an_item_whose_quote_is_not_in_the_text_is_dropped_and_named() -> None:
    """An entity nobody can cite is worse than a missing one: the report would
    cite it, and the citation would point nowhere."""
    invented = entity("Ghost Corp", evidence="a price war broke out in Q3")
    graph, models = graph_for(
        [
            reply({"entities": [entity("Acme HR"), invented]}),
            reply({"relationships": []}),
            reply({"rules": []}),
        ]
    )

    result = await graph.ainvoke(initial_build_state(SCENARIO), config=one_build())

    assert [e["name"] for e in result["entities"]] == ["Acme HR"], "the citable one survived"
    assert result["uncited"] == ["Ghost Corp"], "and the other is named, not silently lost"
    assert models["gemini-3.8-flash"].calls == 3, (
        "dropped per item rather than sent back for repair: a batch gate would "
        "have risked the entity that was already right"
    )


async def test_a_quote_the_model_re_wrapped_is_still_accepted() -> None:
    """Benefit of the doubt where it is due: a model collapsing a line break has
    not fabricated anything."""
    source = "Acme HR enters the\nIndian SMB market at 999 INR per seat."
    graph, _ = graph_for(
        [
            reply({"entities": [entity("Acme HR", evidence="Acme HR enters the Indian SMB")]}),
            reply({"relationships": []}),
            reply({"rules": []}),
        ]
    )

    result = await graph.ainvoke(initial_build_state(source), config=one_build())

    [where] = result["entities"][0]["provenance"]
    assert source[where["start"] : where["end"]] == "Acme HR enters the\nIndian SMB"


async def test_a_span_is_cited_to_the_document_it_came_from() -> None:
    """Seed documents keep their own labels, which is why they are not joined into
    one blob before chunking: every citation would say `doc_1`."""
    document = f"Beta Payroll has served {SHARED_QUOTE} since 2015."
    found = reply({"entities": [entity("Acme HR", evidence=SHARED_QUOTE)]})
    graph, _ = graph_for([found, found, reply({"relationships": []}), reply({"rules": []})])

    result = await graph.ainvoke(initial_build_state(SCENARIO, [document]), config=one_build())

    [acme] = result["entities"]
    assert {where["doc"] for where in acme["provenance"]} == {"scenario", "doc_1"}
    by_doc = {where["doc"]: where for where in acme["provenance"]}
    assert SCENARIO[by_doc["scenario"]["start"] : by_doc["scenario"]["end"]] == SHARED_QUOTE
    assert document[by_doc["doc_1"]["start"] : by_doc["doc_1"]["end"]] == SHARED_QUOTE


async def test_a_merge_keeps_every_citation_even_when_the_quotes_differ() -> None:
    """Found on a live build. Two spellings of one company, quoted differently,
    fold into one entity — which then holds a span whose words are not its own
    `evidence` string. That is correct: the span is the authority, and slicing the
    document at it yields the words that actually supported that mention."""
    graph, _ = graph_for(
        [
            reply(
                {
                    "entities": [
                        entity("Finch HR", confidence=0.7, evidence="A new AI HR-tech startup"),
                        entity("Finch HR Inc.", confidence=0.95, evidence="999 INR per seat"),
                    ]
                }
            ),
            reply({"relationships": []}),
            reply({"rules": []}),
        ]
    )

    result = await graph.ainvoke(initial_build_state(SCENARIO), config=one_build())

    [finch] = result["entities"]
    assert finch["name"] == "Finch HR Inc.", "the most confident spelling survives"
    assert finch["evidence"] == "999 INR per seat"
    assert len(finch["provenance"]) == 2, "both citations kept"
    quoted = {SCENARIO[w["start"] : w["end"]] for w in finch["provenance"]}
    assert quoted == {"A new AI HR-tech startup", "999 INR per seat"}
