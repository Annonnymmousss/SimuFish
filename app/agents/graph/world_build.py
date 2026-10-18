"""The world-build pipeline: the project's first real graph.

```
extract_entities → extract_relations → resolve_entities → derive_rules
        │                                                      │
        │                                                      ▼
        │                                         await_human_approval ◄──┐
        │                                                      │          │
        │                                                      ▼          │
        │                                              apply_review ──────┘
        │                                                      │  (revise, or refused)
        └─(confidence too low)→ request_clarification → END    └─(approved)→ END
```

Small nodes rather than one function, which is the rule this package states. The
difference shows up the first time a run fails: extraction is cached and
resolution is deterministic, so a failure in rule derivation re-runs *that* node
instead of paying for the whole pipeline again, and each step is separately
visible in a trace. It is also why the pause is two nodes: suspending for a human
and applying what the human said are different jobs, and only the second one has
anything to merge.

`await_human_approval` calls `interrupt()`, which is not "return early". The node
stops mid-flight, the checkpoint records that the graph is waiting, and the
process may be restarted or killed in between — the build is a durable object
that happens to be blocked on a person, not a request holding a connection open.
Resuming re-runs the node from the top, and `interrupt()` returns the reviewer's
answer instead of suspending again.

What belongs to which phase: the graph mechanics — routing on confidence, node
caching, the approval interrupt and the provenance of a human decision — are
Phase 3. The depth behind each node is Phase 4: embedding-based entity
resolution, graph validation and metrics, provenance back to source spans, and
the extraction evals that say whether any of it is accurate.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from langgraph.cache.memory import InMemoryCache
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import CachePolicy, interrupt
from pydantic import BaseModel, Field

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import run_structured
from app.core.logging import get_logger
from app.domain.review import (
    BuildStatus,
    PendingReview,
    Review,
    ReviewEntry,
    entity_key,
    relationship_key,
    rule_key,
)
from app.domain.review import apply_review as domain_apply_review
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


def append_by_id(
    current: list[dict[str, Any]] | None, incoming: list[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """Append, ignoring ids already present — the same contract `SimState` gives
    its event channel, for the same reason: a resumed or forked graph re-runs the
    node that wrote the entry, and an audit trail that doubles its entries on a
    replay is not an audit trail. Entry ids are derived from position, so the
    second write is byte-identical to the first and drops out here.
    """
    merged = list(current or [])
    seen = {entry["id"] for entry in merged}
    for entry in incoming or []:
        if entry["id"] not in seen:
            seen.add(entry["id"])
            merged.append(entry)
    return merged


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
    #: The decision the reviewer just handed back, between the node that collected
    #: it and the node that applies it. Cleared once applied, so a replay of the
    #: applying node cannot find a second decision to act on.
    review: NotRequired[dict[str, Any] | None]
    #: Every human decision on this build, oldest first. Append-only.
    provenance: Annotated[list[dict[str, Any]], append_by_id]
    #: Why the last round was refused, shown back with the next review request.
    rejected: NotRequired[list[str]]
    #: Set only on a build that was forked from another one: which build, which
    #: checkpoint, and when. It lives in state rather than in the checkpoint's
    #: metadata because metadata belongs to one checkpoint — the next node would
    #: write a checkpoint without it, and a lineage that disappears after one
    #: step is not a lineage. No node writes this; `fork` sets it on the copy.
    forked_from: NotRequired[dict[str, Any] | None]


class WorldBuildUpdate(TypedDict, total=False):
    """What a node may write. All optional: a node writes only what it owns."""

    entities: list[dict[str, Any]]
    relationships: list[dict[str, Any]]
    rules: list[dict[str, Any]]
    status: BuildStatus
    unclear: list[str]
    merged: dict[str, list[str]]
    review: dict[str, Any] | None
    provenance: list[dict[str, Any]]
    rejected: list[str]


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

    async def await_human_approval(state: WorldBuildState) -> WorldBuildUpdate:
        """Suspend until a human has reviewed the draft (PRD 4.5).

        The call to `interrupt()` does not return on the way in: it raises, the
        checkpoint records a graph waiting at this node, and the process is free
        to exit. When the build is resumed with a decision, the node runs again
        from the top and `interrupt()` hands back what the reviewer said.

        The decision is validated here, at the edge of the graph, because a
        resume value arrives from outside and is persisted before this node ever
        sees it — a malformed one would otherwise be replayed on every recovery.
        """
        answer = interrupt(_review_request(state).model_dump())
        review = Review.model_validate(answer)
        _log.info(
            "world.review_received",
            decision=review.decision,
            by=review.by,
            edits=not review.edits.is_empty,
        )
        return {"review": review.model_dump()}

    async def apply_review(state: WorldBuildState) -> WorldBuildUpdate:
        """Merge the reviewer's edits onto the draft and record what they did.

        Merged, not substituted: an edit names a field, and everything it does
        not name survives — including the evidence spans and the aliases
        resolution folded in, which the review screen may never have shown.

        No model call, and no clock: the decision carries its own timestamp, so
        this node produces the same result every time it is replayed.
        """
        review = Review.model_validate(state["review"])
        history = state.get("provenance") or []
        outcome = domain_apply_review(
            entities=state["entities"],
            relationships=state["relationships"],
            rules=state["rules"],
            edits=review.edits,
        )
        entry = ReviewEntry(
            # Position in the history, not a fresh uuid: replay-stable by
            # construction, which is what lets the channel deduplicate it.
            id=f"rev{len(history) + 1}",
            decision=review.decision,
            by=review.by,
            at=review.at,
            note=review.note,
            changes=tuple(outcome.changes),
            rejections=tuple(outcome.rejections),
        )
        update: WorldBuildUpdate = {
            "review": None,
            "provenance": [entry.model_dump()],
            "rejected": outcome.rejections,
        }
        if not outcome.applied:
            # Atomic: nothing is applied, and the build goes back for another
            # look with the reasons attached. A half-applied round would leave
            # the reviewer reading a draft neither they nor the model produced.
            _log.info("world.review_refused", reasons=outcome.rejections)
            return {**update, "status": "awaiting_approval"}

        if outcome.changes:
            update |= {
                "entities": outcome.entities,
                "relationships": outcome.relationships,
                "rules": outcome.rules,
            }
        _log.info(
            "world.review_applied",
            decision=review.decision,
            changes=len(outcome.changes),
            entry=entry.id,
        )
        return {
            **update,
            "status": "approved" if review.decision == "approve" else "awaiting_approval",
        }

    return {
        "extract_entities": extract_entities,
        "extract_relations": extract_relations,
        "resolve_entities": resolve_entities,
        "derive_rules": derive_rules,
        "request_clarification": request_clarification,
        "await_human_approval": await_human_approval,
        "apply_review": apply_review,
    }


def _review_request(state: WorldBuildState) -> PendingReview:
    """What the reviewer is asked, and the keys they must use to answer it.

    The draft itself is already on the state the inspect endpoint returns; the
    keys are the part a reviewer cannot derive, since rules are addressed by
    their position in the list they were shown.
    """
    history = state.get("provenance") or []
    return PendingReview(
        revision=len(history) + 1,
        entity_keys=tuple(entity_key(index, item) for index, item in enumerate(state["entities"])),
        relationship_keys=tuple(
            relationship_key(index, item) for index, item in enumerate(state["relationships"])
        ),
        rule_keys=tuple(rule_key(index, item) for index, item in enumerate(state["rules"])),
        rejected=tuple(state.get("rejected") or []),
    )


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


def after_review(state: WorldBuildState) -> Literal["await_human_approval", "__end__"]:
    """Approval is the only way out.

    A revision, or a round that was refused, goes back to the interrupt — with
    the revised draft, so the reviewer judges what their edits actually produced
    rather than what they meant them to produce.
    """
    # `END` spelled out, because a conditional edge's return type has to be a
    # Literal and `END` is typed as a plain str.
    return "__end__" if state["status"] == "approved" else "await_human_approval"


def build_world_graph(
    pipeline: LLMPipeline,
    *,
    prompts: PromptRegistry | None = None,
    cache_extraction: bool = False,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> Any:
    """Compile the pipeline.

    `cache_extraction` memoises the first node on its inputs, which makes
    iterating on the nodes below it free — the scenario text does not change
    while you are fixing rule derivation.

    A `checkpointer` is what makes the approval interrupt usable. Compiled
    without one the graph still pauses and still reports what it is waiting for,
    which is the trap: it looks like it worked, but there is nothing to resume
    from, so the extraction was paid for and thrown away. The service always
    supplies one.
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
    graph.add_node("await_human_approval", nodes["await_human_approval"])
    graph.add_node("apply_review", nodes["apply_review"])

    graph.add_edge(START, "extract_entities")
    graph.add_conditional_edges("extract_entities", needs_clarification)
    graph.add_edge("extract_relations", "resolve_entities")
    graph.add_edge("resolve_entities", "derive_rules")
    graph.add_edge("derive_rules", "await_human_approval")
    graph.add_edge("await_human_approval", "apply_review")
    graph.add_conditional_edges("apply_review", after_review)
    graph.add_edge("request_clarification", END)

    return graph.compile(
        cache=InMemoryCache() if cache_extraction else None, checkpointer=checkpointer
    )


def initial_build_state(scenario: str, documents: str = "") -> WorldBuildState:
    return WorldBuildState(
        scenario=scenario,
        documents=documents,
        entities=[],
        relationships=[],
        rules=[],
        status="extracting",
        review=None,
        provenance=[],
        rejected=[],
        forked_from=None,
    )
