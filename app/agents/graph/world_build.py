"""The world-build pipeline: the project's first real graph.

```
extract_entities → extract_relations → resolve_entities → derive_rules → await_approval
        │
        └─(confidence too low)→ request_clarification → END
```

Five nodes rather than one function, which is the rule this package states. The
difference shows up the first time a run fails: extraction is cached and
resolution is deterministic, so a failure in rule derivation re-runs *that* node
instead of paying for the whole pipeline again, and each step is separately
visible in a trace.

What belongs to which phase: the graph mechanics — routing on confidence, node
caching, the approval pause — are 3.2. The depth behind each node is Phase 4:
embedding-based entity resolution, graph validation and metrics, provenance back
to source spans, and the extraction evals that say whether any of it is accurate.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from langgraph.cache.memory import InMemoryCache
from langgraph.graph import END, START, StateGraph
from langgraph.types import CachePolicy
from pydantic import BaseModel, Field

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import run_structured
from app.core.logging import get_logger
from app.domain.world import (
    MIN_CONFIDENCE,
    Entity,
    Relationship,
    WorldRule,
    normalise,
)

_log = get_logger("app.agents.graph.world_build")

#: Extraction is the expensive, deterministic-input step: worth caching while a
#: developer iterates on the nodes downstream of it.
_EXTRACTION_TTL_SECONDS = 3_600

BuildStatus = Literal["extracting", "needs_clarification", "awaiting_approval", "failed"]


# ------------------------------------------------------------------ llm outputs


# The list key is **required** on each of these, though it may be empty. A reply
# that omits it would otherwise parse as "nothing found" — indistinguishable from
# a model that answered a different question, which is how a wrong-shaped reply
# once became a silently empty world.
class ExtractedEntities(BaseModel):
    entities: list[Entity] = Field(max_length=20)


class ExtractedRelationships(BaseModel):
    relationships: list[Relationship] = Field(max_length=60)


class DerivedRules(BaseModel):
    rules: list[WorldRule] = Field(max_length=10)


# -------------------------------------------------------------------- the state


def replace_last[T](_current: T | None, incoming: T | None) -> T | None:
    """Each of these channels is owned by exactly one node, which overwrites it."""
    return incoming


class WorldBuildState(TypedDict):
    """State for one build. Small by construction: text in, structured world out.

    Entities, relationships and rules are held as **plain dicts**, not Pydantic
    instances. LangGraph serialises state on every node and warns that it will
    refuse unregistered types in a future version, so keeping state to
    msgpack-native data avoids maintaining a serializer allowlist in 3.3's
    Postgres checkpointer. Nodes validate on read, where they want typed access.
    """

    scenario: str
    documents: str
    entities: Annotated[list[dict[str, Any]], replace_last]
    relationships: Annotated[list[dict[str, Any]], replace_last]
    rules: Annotated[list[dict[str, Any]], replace_last]
    status: BuildStatus
    #: Names the user needs to clarify, when confidence was too low to proceed.
    unclear: NotRequired[list[str]]
    #: Entity names folded together during resolution, for the review screen.
    merged: NotRequired[dict[str, list[str]]]


class WorldBuildUpdate(TypedDict, total=False):
    """What a node may write. All optional: a node writes only what it owns."""

    entities: list[dict[str, Any]]
    relationships: list[dict[str, Any]]
    rules: list[dict[str, Any]]
    status: BuildStatus
    unclear: list[str]
    merged: dict[str, list[str]]


# --------------------------------------------------------------------- the nodes


def build_nodes(pipeline: LLMPipeline, prompts: PromptRegistry | None = None) -> dict[str, Any]:
    """The five node callables, closed over the LLM pipeline they use."""
    registry = prompts or PromptRegistry()

    async def extract_entities(state: WorldBuildState) -> WorldBuildUpdate:
        result = await run_structured(
            pipeline,
            task="world_build",
            prompt=registry.render(
                "world.extract_entities",
                scenario=state["scenario"],
                documents=state["documents"] or "(none)",
            ),
            output=ExtractedEntities,
            fallback=lambda: ExtractedEntities(entities=[]),
            max_output_tokens=4_000,
            prompts=registry,
        )
        _log.info("world.entities_extracted", count=len(result.value.entities))
        return {
            "entities": [entity.model_dump() for entity in result.value.entities],
            "status": "extracting",
        }

    async def extract_relations(state: WorldBuildState) -> WorldBuildUpdate:
        names = [entity["name"] for entity in state["entities"]]
        result = await run_structured(
            pipeline,
            task="world_build",
            prompt=registry.render(
                "world.extract_relations", scenario=state["scenario"], entities=", ".join(names)
            ),
            output=ExtractedRelationships,
            # Gate 2 is what stops the model inventing nodes: a relationship may
            # only connect entities extraction already found.
            checks=[_endpoints_exist(names)],
            fallback=lambda: ExtractedRelationships(relationships=[]),
            max_output_tokens=4_000,
            prompts=registry,
        )
        _log.info("world.relations_extracted", count=len(result.value.relationships))
        return {"relationships": [edge.model_dump() for edge in result.value.relationships]}

    async def resolve_entities(state: WorldBuildState) -> WorldBuildUpdate:
        """Deterministic: fold duplicate spellings, then repoint relationships.

        No model call. Phase 4 adds embedding similarity for the near-duplicates
        normalisation cannot catch; this handles the ones it can, exactly.
        """
        entities = [Entity.model_validate(item) for item in state["entities"]]
        resolved, merged = _fold_duplicates(entities)

        canonical = {alias: entity.name for entity in resolved for alias in entity.aliases}
        canonical |= {entity.name: entity.name for entity in resolved}

        kept: list[dict[str, Any]] = []
        for item in state["relationships"]:
            edge = Relationship.model_validate(item)
            source = canonical.get(edge.source, edge.source)
            target = canonical.get(edge.target, edge.target)
            # Merging two names can turn an edge into a self-loop, which says nothing.
            if source != target:
                moved = edge.model_copy(update={"source": source, "target": target})
                kept.append(moved.model_dump())

        if merged:
            _log.info("world.entities_merged", merges=merged)
        return {
            "entities": [entity.model_dump() for entity in resolved],
            "relationships": kept,
            "merged": merged,
        }

    async def derive_rules(state: WorldBuildState) -> WorldBuildUpdate:
        result = await run_structured(
            pipeline,
            task="world_build",
            prompt=registry.render(
                "world.derive_rules",
                scenario=state["scenario"],
                entities=", ".join(entity["name"] for entity in state["entities"]),
            ),
            output=DerivedRules,
            fallback=lambda: DerivedRules(rules=[]),
            max_output_tokens=3_000,
            prompts=registry,
        )
        _log.info(
            "world.rules_derived",
            count=len(result.value.rules),
            code_enforced=sum(1 for rule in result.value.rules if rule.enforced_by == "code"),
        )
        return {"rules": [rule.model_dump() for rule in result.value.rules]}

    async def request_clarification(state: WorldBuildState) -> WorldBuildUpdate:
        """Stop and name what was unclear, rather than building on a guess."""
        unclear = [
            entity["name"]
            for entity in state["entities"]
            if float(entity["confidence"]) < MIN_CONFIDENCE
        ]
        _log.info("world.clarification_requested", unclear=unclear)
        return {"status": "needs_clarification", "unclear": unclear or ["(nothing extracted)"]}

    async def await_approval(state: WorldBuildState) -> WorldBuildUpdate:
        """A world is never used unreviewed (PRD 4.5).

        Phase 3.4 turns this into a real `interrupt()` so the graph suspends here
        and resumes on a human decision; for now it marks the state and ends,
        which is the same contract with a cruder pause.
        """
        return {"status": "awaiting_approval"}

    return {
        "extract_entities": extract_entities,
        "extract_relations": extract_relations,
        "resolve_entities": resolve_entities,
        "derive_rules": derive_rules,
        "request_clarification": request_clarification,
        "await_approval": await_approval,
    }


def _endpoints_exist(names: Sequence[str]) -> Any:
    """Gate 2 for relationships: endpoints must be entities we actually extracted."""
    known = set(names)

    def check(value: ExtractedRelationships) -> list[str]:
        unknown = sorted(
            {
                endpoint
                for relationship in value.relationships
                for endpoint in (relationship.source, relationship.target)
                if endpoint not in known
            }
        )
        if not unknown:
            return []
        return [
            f"these are not extracted entities: {', '.join(unknown)}; "
            f"use only: {', '.join(sorted(known))}"
        ]

    return check


def _fold_duplicates(entities: Sequence[Entity]) -> tuple[list[Entity], dict[str, list[str]]]:
    """Merge entities whose names normalise to the same key.

    The survivor is the most confident one; the others become its aliases, so the
    review screen can show what was folded and a human can undo it.
    """
    groups: dict[str, list[Entity]] = {}
    for entity in entities:
        groups.setdefault(normalise(entity.name), []).append(entity)

    resolved: list[Entity] = []
    merged: dict[str, list[str]] = {}
    for group in groups.values():
        if len(group) == 1:
            resolved.append(group[0])
            continue
        best, *rest = sorted(group, key=lambda entity: entity.confidence, reverse=True)
        aliases = tuple(dict.fromkeys([*best.aliases, *(other.name for other in rest)]))
        resolved.append(best.model_copy(update={"aliases": aliases}))
        merged[best.name] = list(aliases)
    return resolved, merged


# --------------------------------------------------------------------- the graph


def needs_clarification(
    state: WorldBuildState,
) -> Literal["extract_relations", "request_clarification"]:
    """Route on extraction quality.

    Nothing extracted, or a majority of entities the text barely supports, means
    the scenario is too thin — and a world built on a guess is worse than no
    world, because everything downstream treats it as fact.
    """
    entities = state["entities"]
    if not entities:
        return "request_clarification"
    weak = sum(1 for entity in entities if float(entity["confidence"]) < MIN_CONFIDENCE)
    return "request_clarification" if weak > len(entities) / 2 else "extract_relations"


def build_world_graph(
    pipeline: LLMPipeline,
    *,
    prompts: PromptRegistry | None = None,
    cache_extraction: bool = False,
) -> Any:
    """Compile the pipeline.

    `cache_extraction` memoises the first node on its inputs, which makes
    iterating on the nodes below it free — the scenario text does not change
    while you are fixing rule derivation.
    """
    nodes = build_nodes(pipeline, prompts)
    graph: StateGraph[WorldBuildState, None, WorldBuildState, WorldBuildState] = StateGraph(
        WorldBuildState
    )

    graph.add_node(
        "extract_entities",
        nodes["extract_entities"],
        cache_policy=CachePolicy(ttl=_EXTRACTION_TTL_SECONDS) if cache_extraction else None,
    )
    for name in ("extract_relations", "resolve_entities", "derive_rules"):
        graph.add_node(name, nodes[name])
    graph.add_node("request_clarification", nodes["request_clarification"])
    graph.add_node("await_approval", nodes["await_approval"])

    graph.add_edge(START, "extract_entities")
    graph.add_conditional_edges("extract_entities", needs_clarification)
    graph.add_edge("extract_relations", "resolve_entities")
    graph.add_edge("resolve_entities", "derive_rules")
    graph.add_edge("derive_rules", "await_approval")
    graph.add_edge("await_approval", END)
    graph.add_edge("request_clarification", END)

    return graph.compile(cache=InMemoryCache() if cache_extraction else None)


def initial_build_state(scenario: str, documents: str = "") -> WorldBuildState:
    return WorldBuildState(
        scenario=scenario,
        documents=documents,
        entities=[],
        relationships=[],
        rules=[],
        status="extracting",
    )
