"""Eval: the world builder, scored against hand labels.

Runs the **whole** pipeline per scenario — chunking, the per-chunk extraction
fan-out, relation extraction, entity resolution with real embeddings, rule
derivation — and scores what comes out at the approval pause. Not the nodes in
isolation: the question this answers is whether a pasted scenario becomes a
usable world, and every stage can ruin that independently.

Which model this measures, and why it is not the production one. The policy
routes `world_build` to `gemini-3.8-flash`, whose free tier allows **20 requests
a day** — about one recording of this suite, with nothing left for the second
attempt that recording always needs. So the suite records against Groq's
`openai/gpt-oss-20b` (1,000 a day) via a provider override, and the gate measures
that. What this still catches is exactly what a gate is for: a prompt or pipeline
change that makes extraction worse. What it cannot tell you is how the production
model scores, which is in the phase note from a live run instead.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.agents.graph.checkpointer import thread_config
from app.agents.graph.world_build import build_world_graph, initial_build_state
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.llm.budget import call_context
from app.memory.embeddings import build_embedder
from app.memory.graph import WorldGraph
from langgraph.checkpoint.memory import InMemorySaver

from tests.evals.conftest import load
from tests.evals.scoring import (
    EntityScore,
    Score,
    alias_index,
    micro_average,
    rule_coverage,
    score_entities,
    score_relations,
)

CASES = load("cases/extraction.yaml")["cases"]
#: Phase 4's gate for entity identification, and the one its exit criterion rests on.
MIN_ENTITY_F1 = 0.8
#: Relations get a *collapse* floor rather than the roadmap's 0.8. The recorded
#: measurement clears 0.8 — but see the test, which explains why a bar there
#: would be a coin flip and this one is not.
MIN_RELATION_F1 = 0.5
#: What the suite is allowed to drop before it is a pipeline bug rather than a
#: model being conservative.
MIN_RULE_COVERAGE = 0.6


@pytest.fixture(scope="session")
async def built(world_pipeline: LLMPipeline, world_settings: Settings) -> dict[str, Any]:
    """Every scenario built once; the assertions below read from this.

    The real embedder, so resolution is measured too — it is local and free, and
    a suite that skipped it would not be scoring the pipeline that ships.
    """
    embedder = await build_embedder(world_settings)
    graph = build_world_graph(
        world_pipeline,
        checkpointer=InMemorySaver(),
        embedder=embedder,
        threshold=world_settings.entity_merge_threshold,
    )
    results: dict[str, Any] = {}
    for case in CASES:
        with call_context(agent_id="eval"):
            await graph.ainvoke(
                initial_build_state(case["scenario"], case.get("documents") or []),
                config=thread_config(f"eval-{case['id']}"),
            )
        results[case["id"]] = dict(
            (await graph.aget_state(thread_config(f"eval-{case['id']}"))).values
        )
    return results


def entity_score(case: dict[str, Any], built: dict[str, Any]) -> EntityScore:
    return score_entities(built[case["id"]]["entities"], case["entities"])


def relation_score(case: dict[str, Any], built: dict[str, Any]) -> Score:
    return score_relations(
        built[case["id"]]["relationships"],
        case["relations"],
        entity_keys=alias_index(case["entities"]),
    )


# ------------------------------------------------------------------- per scenario


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_the_entities_a_scenario_turns_on_are_found(
    case: dict[str, Any], built: dict[str, Any], scorecard: dict[str, Any]
) -> None:
    """Identification, not classification: whether the actors, market, regulator
    and channels the text names came out at all."""
    score = entity_score(case, built)
    scorecard[f"entities.{case['id']}"] = round(score.identification.f1, 2)

    assert score.identification.f1 >= MIN_ENTITY_F1, (
        f"{case['id']}: {score.identification}. "
        f"missed={list(score.missed)} spurious={list(score.spurious)}"
    )


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_every_extracted_item_is_citable(case: dict[str, Any], built: dict[str, Any]) -> None:
    """The 4.2 contract, measured rather than assumed: a world nothing can cite
    is a world a report cannot use."""
    state = built[case["id"]]
    for item in [*state["entities"], *state["relationships"], *state["rules"]]:
        assert item["provenance"], f"{case['id']}: {item} has no citation"


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_the_rules_a_scenario_states_are_derived(
    case: dict[str, Any], built: dict[str, Any], scorecard: dict[str, Any]
) -> None:
    """Coverage of kinds, not of wording: two phrasings of a price floor are one
    rule, and demanding a sentence would measure phrasing."""
    coverage = rule_coverage(built[case["id"]]["rules"], case["rule_kinds"])
    scorecard[f"rules.{case['id']}"] = round(coverage, 2)

    assert coverage >= MIN_RULE_COVERAGE, (
        f"{case['id']}: covered {coverage:.0%} of {case['rule_kinds']}, got "
        f"{sorted({rule['kind'] for rule in built[case['id']]['rules']})}"
    )


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_the_world_is_reviewable_rather_than_finished(
    case: dict[str, Any], built: dict[str, Any]
) -> None:
    """Every scenario here is rich enough to build on, so none should route to
    clarification — and none should be approved without a human either."""
    state = built[case["id"]]

    assert state["status"] == "extracting", state.get("unclear")
    assert state["entities"], "a world with no entities would have asked for help"


# ------------------------------------------------------------------ across the set


def test_entity_identification_meets_the_phase_gate(
    built: dict[str, Any], scorecard: dict[str, Any]
) -> None:
    """Phase 4's exit criterion, pooled across the three scenarios.

    Pooled counts rather than a mean of F1s: averaging per-scenario F1 lets a
    four-entity scenario outvote a six-entity one, while pooling weights every
    decision equally.
    """
    pooled = micro_average(entity_score(case, built).identification for case in CASES)
    scorecard["entities.f1 (pooled)"] = round(pooled.f1, 2)
    scorecard["entities.precision"] = round(pooled.precision, 2)
    scorecard["entities.recall"] = round(pooled.recall, 2)

    assert pooled.f1 >= MIN_ENTITY_F1, f"pooled entity {pooled}"


def test_relation_extraction_has_not_collapsed(
    built: dict[str, Any], scorecard: dict[str, Any]
) -> None:
    """Relation F1 is reported, and floored far below where it sits.

    The roadmap asks for a gate at 0.8 and the recorded suite measures **0.80** —
    so the bar is met. It is still not where the gate goes, for a reason the
    recordings themselves supplied: the same unchanged suite produced relation F1
    of 0.83, 0.71 and 0.59 across three recordings on one model, and 0.11 on
    another. With fourteen expected relations across three scenarios, two
    different decisions move F1 by more than a tenth, so a threshold sitting
    exactly on the measurement flips on sampling rather than on regressions.

    A bar fitted to today's figure cannot detect the regression it was fitted to.
    The floor here is set where it catches a *collapse* — the 0.11 case, where a
    model stopped asserting ties at all — and nothing narrower is claimed. The
    way to earn a real gate is more scenarios, not a tighter number.
    """
    pooled = micro_average(relation_score(case, built) for case in CASES)
    scorecard["relations.f1 (pooled, floored not gated)"] = round(pooled.f1, 2)
    scorecard["relations.precision"] = round(pooled.precision, 2)
    scorecard["relations.recall"] = round(pooled.recall, 2)

    assert pooled.f1 >= MIN_RELATION_F1, f"pooled relation {pooled}"


def test_the_type_a_found_entity_is_given_is_usually_right(
    built: dict[str, Any], scorecard: dict[str, Any]
) -> None:
    """Classification, over the entities that were identified. Separate from F1
    because a drop in a combined number could mean either, and the two have
    different fixes."""
    accuracies = [entity_score(case, built).type_accuracy for case in CASES]
    mean = sum(accuracies) / len(accuracies)
    scorecard["entities.type accuracy"] = round(mean, 2)

    assert mean >= 0.6, f"types were right {mean:.0%} of the time"


def test_a_built_world_is_connected_enough_to_simulate(
    built: dict[str, Any], scorecard: dict[str, Any]
) -> None:
    """The 4.4 report as a measurement rather than a message.

    Reported rather than gated: a connected world is what relation extraction
    buys, and a threshold fitted to today's figure would be one that cannot fail.
    """
    from app.domain.world import Entity, Relationship

    islands = 0
    for case in CASES:
        state = built[case["id"]]
        graph = WorldGraph(
            [Entity.model_validate(item) for item in state["entities"]],
            [Relationship.model_validate(item) for item in state["relationships"]],
        )
        islands += graph.report().components
    scorecard["graph.components (NOT GATED)"] = islands

    assert islands >= len(CASES), "every scenario has at least one component"
