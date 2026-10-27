"""Ablations: what the closed type set and the evidence requirement actually cost.

Both are decisions made on reasoning in Phase 4.2, and reasoning is where a
prompt change goes to die unmeasured. Each arm is the same pipeline with one
thing removed, scored against the same hand labels:

* **Closed type set vs open.** The argument was that an open set is not a type
  set — `competes_with`, `competitor_of` and `rivals` in one graph means every
  query has to know all three. The question an ablation can answer is whether
  closing it costs *recall*: does forcing six types make a model drop things that
  fit none of them?
* **Evidence span vs none.** Requiring a verbatim quote is what makes a world
  citable, and the worry was that it suppresses extraction — a model unwilling to
  claim what it cannot quote. Dropping the requirement measures that directly.

**Both arms came out against the reasoning that produced them**, which is the
only reason an ablation is worth the quota: the closed type set turned out to
matter far more than the argument for it claimed, and the citation requirement
turned out to cost nothing and buy precision. Each test says what it measured
rather than what I expected.

Only entity extraction is ablated. Both decisions live in that prompt, and
running the relation and rule stages again would spend quota measuring something
neither arm changes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, get_args

import pytest
from app.agents.chunking import chunk_sources
from app.agents.graph.world_build import ExtractedEntities
from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import run_structured
from app.domain.world import EntityType, Fraction
from app.llm.budget import call_context
from pydantic import BaseModel, ConfigDict, Field

from tests.evals.conftest import load
from tests.evals.scoring import Score, micro_average, score_entities

#: The six the production prompt allows, for spotting what an open arm invents.
CLOSED_TYPES = get_args(EntityType)

CASES = load("cases/extraction.yaml")["cases"]
#: The arms' own prompts. Experiment-only, so they live beside the eval rather
#: than in `app/agents/prompts/templates/`, where every file is something the
#: application actually sends.
VARIANTS = PromptRegistry(directory=Path(__file__).parent / "prompts")
#: The app's registry, for the `system.*` templates the structured runner appends
#: — the arms differ in the extraction prompt, not in how JSON is asked for.
SYSTEM = PromptRegistry()


class OpenEntity(BaseModel):
    """The open-type arm: `type` is whatever the model felt like saying."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    type: str = Field(min_length=1, max_length=60)
    summary: str = Field(min_length=3, max_length=300)
    confidence: Fraction
    evidence: str = Field(min_length=3, max_length=400)


class OpenEntities(BaseModel):
    entities: list[OpenEntity] = Field(max_length=20)


class BareEntity(BaseModel):
    """The no-evidence arm: closed types, nothing to cite."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    type: EntityType
    summary: str = Field(min_length=3, max_length=300)
    confidence: Fraction


class BareEntities(BaseModel):
    entities: list[BareEntity] = Field(max_length=20)


def test_the_variant_prompts_meet_the_same_contract() -> None:
    """An arm that cheated on the prompt contract would not be comparable."""
    assert sorted(VARIANTS.validate_all()) == [
        "world.extract_entities_bare",
        "world.extract_entities_open",
    ]


async def _extract(
    pipeline: LLMPipeline,
    case: dict[str, Any],
    prompt: str,
    output: type[BaseModel],
    *,
    registry: PromptRegistry = VARIANTS,
) -> list[dict[str, Any]]:
    """Entity extraction for one scenario, chunk by chunk, with one variant."""
    found: list[dict[str, Any]] = []
    for chunk in chunk_sources(case["scenario"], case.get("documents") or []):
        with call_context(agent_id=f"ablation-{prompt}"):
            result = await run_structured(
                pipeline,
                task="world_build",
                prompt=registry.render(prompt, source=chunk.text),
                output=output,
                fallback=lambda: output.model_validate({"entities": []}),
                # The same sampling the pipeline uses, or the arms differ in two
                # things at once and the comparison measures neither.
                temperature=0.0,
                seed=7,
                max_output_tokens=4_000,
                prompts=SYSTEM,
            )
        found += [item.model_dump() for item in result.value.entities]  # type: ignore[attr-defined]
    return found


@pytest.fixture(scope="session")
async def arms(world_pipeline: LLMPipeline) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Three arms, every scenario, once.

    The control runs the **production** prompt through this same code, so the
    comparison is not against a number quoted from another module. It costs
    nothing to record: the prompt, the model and the parameters are identical to
    the ones the main eval already cached, so the control arm is cache hits.
    """
    results: dict[str, dict[str, list[dict[str, Any]]]] = {
        "control": {},
        "open": {},
        "bare": {},
    }
    for case in CASES:
        results["control"][case["id"]] = await _extract(
            world_pipeline, case, "world.extract_entities", ExtractedEntities, registry=SYSTEM
        )
        results["open"][case["id"]] = await _extract(
            world_pipeline, case, "world.extract_entities_open", OpenEntities
        )
        results["bare"][case["id"]] = await _extract(
            world_pipeline, case, "world.extract_entities_bare", BareEntities
        )
    return results


def _pooled(found: dict[str, list[dict[str, Any]]]) -> Score:
    return micro_average(
        score_entities(found[case["id"]], case["entities"]).identification for case in CASES
    )


def test_the_closed_type_set_earns_itself(
    arms: dict[str, dict[str, list[dict[str, Any]]]], scorecard: dict[str, Any]
) -> None:
    """Measured, and the result was not the one the decision was argued on.

    Phase 4.2 justified a closed type set on query hygiene: an open set means one
    concept appears under several labels and every filter has to know all of
    them. That turns out to be the lesser half. The larger effect is on *what
    counts as a thing at all* — identification falls from **0.94 to 0.67** when
    the list is removed, because the model starts returning whatever the passage
    mentions rather than the actors a simulation can use.

    The sprawl is real too, and visible even in a small sample: the open arm
    minted `regulator` where the closed set says `regulation`, and `startup`
    where it says `company`. A retrieval filter on `type == "regulation"` misses
    the first silently, which is the failure this decision was made to avoid.
    """
    control, opened = _pooled(arms["control"]), _pooled(arms["open"])
    minted = {str(item["type"]) for found in arms["open"].values() for item in found}
    outside = minted - set(CLOSED_TYPES)
    scorecard["ablation.closed types.f1"] = round(control.f1, 2)
    scorecard["ablation.open types.f1"] = round(opened.f1, 2)
    scorecard["ablation.open types.labels outside the set"] = len(outside)

    assert control.f1 > opened.f1, (
        f"closed {control} vs open {opened} — if this ever flips, the type list "
        "has stopped earning its place"
    )
    assert outside, (
        f"an open set produced only {sorted(minted)}, all of them already in the "
        "closed set — which would make the type list unnecessary rather than wrong"
    )
    print(f"\n  open-set labels: {sorted(minted)} (outside the six: {sorted(outside)})")


def test_requiring_a_quote_makes_extraction_more_careful_not_less_complete(
    arms: dict[str, dict[str, list[dict[str, Any]]]], scorecard: dict[str, Any]
) -> None:
    """The other decision measured, and this one came out backwards too.

    The worry was that demanding a verbatim quote would *suppress* extraction —
    that a model unwilling to claim what it cannot cite would find less, forcing a
    choice between a complete world and a citable one. It finds slightly *more*
    without the requirement, and more of it is wrong: precision drops while recall
    barely moves. Asking for a quote makes a model check whether the text really
    says the thing, which is the same discipline the requirement was introduced
    for in the first place — it just pays off in precision rather than in
    citations alone.
    """
    control, bare = _pooled(arms["control"]), _pooled(arms["bare"])
    scorecard["ablation.with evidence.f1"] = round(control.f1, 2)
    scorecard["ablation.with evidence.precision"] = round(control.precision, 2)
    scorecard["ablation.no evidence.f1"] = round(bare.f1, 2)
    scorecard["ablation.no evidence.precision"] = round(bare.precision, 2)
    scorecard["ablation.no evidence.recall"] = round(bare.recall, 2)

    assert bare.found > 0, "the arm produced nothing, so it measures nothing"
    assert control.precision > bare.precision, (
        f"with evidence {control} vs without {bare} — the citation requirement is "
        "supposed to cost precision nothing and apparently gains it"
    )
