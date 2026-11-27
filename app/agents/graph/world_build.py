"""The world-build pipeline: the project's first real graph.

```
START ──Send per chunk──▶ extract_entities ──▶ merge_entities (deferred)
                                                     │
                     ┌───────────────────────────────┴─────────────┐
            (confidence too low)                            (confident)
          request_clarification → END          extract_relations → resolve_entities
                                                                        │
                                                                        ▼
                                                                  derive_rules
                                                                        │
                                                                  generate_personas
                                                                        │
                                                      await_human_approval ◄──┐
                                                                        │     │
                                                                apply_review ─┘
                                                                        │  (revise/refused)
                                                          (approved) → END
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

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from langgraph.cache.memory import InMemoryCache
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import CachePolicy, Send, interrupt
from pydantic import BaseModel, Field

from app.agents.chunking import DEFAULT_MAX_TOKENS, Chunk, chunk_sources, locate
from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.resolution import DEFAULT_THRESHOLD, resolve
from app.agents.structured import run_structured
from app.core.logging import get_logger
from app.domain.population import PopulationConfig, diversity, generate_population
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
    AgentProfile,
    DraftEntity,
    DraftRelationship,
    DraftRule,
    Entity,
    Provenance,
    Relationship,
    WorldRule,
)
from app.memory.embeddings import Embedder

_log = get_logger("app.agents.graph.world_build")

#: Extraction is the expensive, deterministic-input step: worth caching while a
#: developer iterates on the nodes downstream of it.
_EXTRACTION_TTL_SECONDS = 3_600

# Reading facts out of a fixed text has one right answer, so every call in this
# graph asks for the least sampling the provider will give it. The first
# extraction eval is what forced this: two recordings of an unchanged suite moved
# relation F1 by 0.12, which is more than the gate it was being measured against,
# so the thing being measured was the sampler rather than the pipeline. A fixed
# seed also makes the response cache useful — a key that includes a seed only
# ever hits again if the seed was pinned.
_EXTRACTION_TEMPERATURE = 0.0
_EXTRACTION_SEED = 7

# Reasoning models spend the output budget thinking *before* they emit anything,
# so a budget that would comfortably hold the answer can still return nothing at
# all — which arrives as an unusable completion rather than as a truncation. The
# unchunked calls see the whole corpus and reason the longest, so they get the
# most room. Measured on `openai/gpt-oss-20b`: one relation extraction spent
# 2,700 output tokens to produce 1,600 characters of JSON.
_ENTITY_OUTPUT_TOKENS = 4_000
_CORPUS_OUTPUT_TOKENS = 10_000


# ------------------------------------------------------------------ llm outputs


# The list key is **required** on each of these, though it may be empty. A reply
# that omits it would otherwise parse as "nothing found" — indistinguishable from
# a model that answered a different question, which is how a wrong-shaped reply
# once became a silently empty world.
class ExtractedEntities(BaseModel):
    entities: list[DraftEntity] = Field(max_length=20)


class ExtractedRelationships(BaseModel):
    relationships: list[DraftRelationship] = Field(max_length=60)


class DerivedRules(BaseModel):
    rules: list[DraftRule] = Field(max_length=10)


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


def append_drafts(
    current: list[dict[str, Any]] | None, incoming: list[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """Collect drafts from every chunk's branch, keyed by name and by where it was found.

    The staging channel the chunk fan-out writes to. One entity may legitimately
    arrive from several chunks — that is what overlap is for — so the key is the
    *mention*: `(name, doc, chunk)`. Twice from one chunk under the same name is a
    duplicate; twice from two chunks is two pieces of evidence for the same thing.

    The name is taken **as written**, not normalised. Normalising here would mean
    two spellings in one chunk collapse to whichever arrived first, and *which
    spelling survives* is resolution's decision, made on confidence. A reducer
    that quietly decided it would be a reducer making an editorial judgement.

    Keyed rather than concatenated for the same reason `SimState.pending_actions`
    is: a replayed branch must not double what it already contributed, and these
    keys are derived from the source rather than generated.
    """
    merged = list(current or [])
    seen = {_draft_key(draft) for draft in merged}
    for draft in incoming or []:
        key = _draft_key(draft)
        if key not in seen:
            seen.add(key)
            merged.append(draft)
    return merged


def append_unique_strings(current: list[str] | None, incoming: list[str] | None) -> list[str]:
    """Collect names from every branch, in order, without repeating one."""
    merged = list(current or [])
    seen = set(merged)
    for name in incoming or []:
        if name not in seen:
            seen.add(name)
            merged.append(name)
    return merged


def _draft_key(draft: dict[str, Any]) -> tuple[str, str, int]:
    first = (draft.get("provenance") or [{}])[0]
    return str(draft["name"]), str(first.get("doc", "")), int(first.get("chunk", -1))


class WorldBuildState(TypedDict):
    """State for one build. Small by construction: text in, structured world out.

    Entities, relationships and rules are held as **plain dicts**, not Pydantic
    instances. LangGraph serialises state on every node and warns that it will
    refuse unregistered types in a future version, so keeping state to
    msgpack-native data avoids maintaining a serializer allowlist in 3.3's
    Postgres checkpointer. Nodes validate on read, where they want typed access.

    Chunks are *not* here. They are a pure function of `scenario` and `documents`,
    which are, so every node that needs them recomputes them instead of the state
    carrying two copies of the same prose through every checkpoint.
    """

    #: Which scenario this build reads. Carried so an approved world can record
    #: its parent: a world with no scenario cannot be compared with its siblings.
    population_config: NotRequired[dict[str, Any]]
    agent_profiles: NotRequired[list[dict[str, Any]]]
    population_report: NotRequired[dict[str, Any]]
    scenario_id: str
    scenario: str
    #: One entry per seed document, so a span can be cited to the document it came
    #: from. Joining them first would make every citation say `doc_1`.
    documents: list[str]
    #: Where the chunk fan-out accumulates, before the fan-in makes it a draft world.
    extracted: Annotated[list[dict[str, Any]], append_drafts]
    entities: Annotated[list[dict[str, Any]], replace_last]
    relationships: Annotated[list[dict[str, Any]], replace_last]
    rules: Annotated[list[dict[str, Any]], replace_last]
    status: BuildStatus
    #: Names the user needs to clarify, when confidence was too low to proceed.
    unclear: NotRequired[list[str]]
    #: Every resolution decision, with the folded entities kept whole so a merge
    #: can be undone. Replaces the name-to-aliases map of 3.2: over-merging two
    #: real competitors is the failure mode here, and a reviewer who suspects it
    #: needs the body of what was folded, not a list of names.
    merges: Annotated[list[dict[str, Any]], replace_last]
    #: The decision the reviewer just handed back, between the node that collected
    #: it and the node that applies it. Cleared once applied, so a replay of the
    #: applying node cannot find a second decision to act on.
    review: NotRequired[dict[str, Any] | None]
    #: Every human decision on this build, oldest first. Append-only. This is the
    #: *review* trail — who changed what. The provenance of an extracted item,
    #: which span in which document supports it, lives on the item.
    provenance: Annotated[list[dict[str, Any]], append_by_id]
    #: Items dropped because their quoted evidence was not in the source. Kept so
    #: the review screen can say what was discarded rather than quietly losing it.
    #: Reduced, not replaced: every chunk's branch writes it in the same super-step,
    #: and this is the third channel in the project to learn that lesson.
    uncited: Annotated[list[str], append_unique_strings]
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

    agent_profiles: list[dict[str, Any]]
    population_report: dict[str, Any]
    entities: list[dict[str, Any]]
    relationships: list[dict[str, Any]]
    rules: list[dict[str, Any]]
    status: BuildStatus
    unclear: list[str]
    merges: list[dict[str, Any]]
    review: dict[str, Any] | None
    provenance: list[dict[str, Any]]
    rejected: list[str]
    extracted: list[dict[str, Any]]
    uncited: list[str]


# --------------------------------------------------------------------- the nodes


class ChunkInput(TypedDict):
    """What one branch of the chunk fan-out is handed.

    The chunk text travels in the `Send` payload rather than in state: the branch
    needs it, every later node can recompute it, and a checkpoint should not carry
    the corpus twice.
    """

    doc: str
    index: int
    start: int
    text: str


def build_nodes(
    pipeline: LLMPipeline,
    prompts: PromptRegistry | None = None,
    chunk_tokens: int = DEFAULT_MAX_TOKENS,
    embedder: Embedder | None = None,
    threshold: float = DEFAULT_THRESHOLD,
) -> dict[str, Any]:
    """The node callables, closed over the LLM pipeline they use."""
    registry = prompts or PromptRegistry()

    async def extract_entities(state: ChunkInput) -> WorldBuildUpdate:
        """One chunk, one call, and a quote located in that chunk for each entity.

        The quote is checked against *this* chunk and no other. A span found
        somewhere else in the corpus would still be a real quote, but it would not
        be the evidence this extraction was looking at, and a citation that points
        at a different passage than the one that produced the claim is worse than
        no citation.
        """
        chunk = _as_chunk(state)
        result = await run_structured(
            pipeline,
            task="world_build",
            prompt=registry.render("world.extract_entities", source=chunk.text),
            output=ExtractedEntities,
            temperature=_EXTRACTION_TEMPERATURE,
            seed=_EXTRACTION_SEED,
            fallback=lambda: ExtractedEntities(entities=[]),
            max_output_tokens=_ENTITY_OUTPUT_TOKENS,
            prompts=registry,
        )
        placed = _place(result.value.entities, [chunk])
        _log.info(
            "world.entities_extracted",
            doc=chunk.doc,
            chunk=chunk.index,
            count=len(placed.cited),
            uncited=len(placed.uncited),
        )
        # `status` is pointedly absent: it belongs to the fan-in. A branch that
        # wrote it would be sixteen branches writing one value, which LangGraph
        # refuses — the fourth channel in this project to teach that lesson.
        return {
            "extracted": [
                Entity(**draft.model_dump(), provenance=(where,)).model_dump()
                for draft, where in placed.cited
            ],
            "uncited": placed.uncited,
        }

    async def merge_entities(state: WorldBuildState) -> WorldBuildUpdate:
        """Fan-in: every chunk's entities become one draft world.

        No model call and no folding of duplicates — that is `resolve_entities`,
        which gets its first real work here, because overlapping chunks guarantee
        the same company arrives twice.
        """
        drafts = list(state["extracted"])
        _log.info("world.entities_merged", mentions=len(drafts))
        return {
            "entities": drafts,
            # Cleared, so a re-entry into the fan-out starts from the chunks
            # rather than from what a previous pass left behind.
            "extracted": [],
            "status": "extracting",
        }

    async def extract_relations(state: WorldBuildState) -> WorldBuildUpdate:
        """One call over the whole corpus, deliberately not chunked.

        Entity extraction is chunked because recall of many small items falls off
        over a long context. Relationships are the opposite case: an edge needs
        both of its endpoints in view at once, and chunking is precisely what
        takes them out of view. So this reads everything, and the quote may be
        found in any chunk.
        """
        chunks = _chunks(state, chunk_tokens)
        names = [entity["name"] for entity in state["entities"]]
        result = await run_structured(
            pipeline,
            task="world_build",
            prompt=registry.render(
                "world.extract_relations",
                source=_corpus(chunks),
                entities=", ".join(dict.fromkeys(names)),
            ),
            output=ExtractedRelationships,
            temperature=_EXTRACTION_TEMPERATURE,
            seed=_EXTRACTION_SEED,
            # One gate, not two: the model may not invent nodes by naming them in
            # edges, and that is something it can genuinely fix on being told. An
            # unquotable edge is dropped per item instead — see `_place`.
            checks=[_endpoints_exist(names)],
            fallback=lambda: ExtractedRelationships(relationships=[]),
            max_output_tokens=_CORPUS_OUTPUT_TOKENS,
            prompts=registry,
        )
        placed = _place(result.value.relationships, chunks)
        _log.info("world.relations_extracted", count=len(placed.cited), uncited=len(placed.uncited))
        return {
            "relationships": [
                Relationship(**draft.model_dump(), provenance=(where,)).model_dump()
                for draft, where in placed.cited
            ],
            "uncited": placed.uncited,
        }

    async def resolve_entities(state: WorldBuildState) -> WorldBuildUpdate:
        """Fold the entities that are one thing, then repoint the edges.

        No model call: the only cost is an embedding, and only for the pairs that
        three cheaper tests could not settle (`app/agents/resolution.py`). With no
        embedder configured this is exactly the normalisation-only fold it has
        always been — the embedding stage is additive, so a machine without the
        model still builds a world, it just leaves the near-duplicates for the
        reviewer.

        Overlapping chunks mean the same company arrives more than once, so this
        node now has real work on every build rather than only when a model
        spelled a name two ways.
        """
        entities = [Entity.model_validate(item) for item in state["entities"]]
        resolution = await resolve(entities, embedder=embedder, threshold=threshold)

        canonical = {
            alias: entity.name for entity in resolution.entities for alias in entity.aliases
        }
        canonical |= {entity.name: entity.name for entity in resolution.entities}

        kept: list[dict[str, Any]] = []
        for item in state["relationships"]:
            edge = Relationship.model_validate(item)
            source = canonical.get(edge.source, edge.source)
            target = canonical.get(edge.target, edge.target)
            # Merging two names can turn an edge into a self-loop, which says nothing.
            if source != target:
                moved = edge.model_copy(update={"source": source, "target": target})
                kept.append(moved.model_dump())

        for left, right, score in resolution.rejected:
            _log.info("world.merge_refused", left=left, right=right, similarity=round(score, 3))
        return {
            "entities": [entity.model_dump() for entity in resolution.entities],
            "relationships": kept,
            "merges": [record.model_dump() for record in resolution.merges],
        }

    async def derive_rules(state: WorldBuildState) -> WorldBuildUpdate:
        """The constraints the referee will enforce on every agent, every round.

        Unchunked for the same reason relationships are: a budget stated in one
        paragraph and a capacity in another are one world's worth of rules, and a
        chunk cannot tell that. A rule nobody can point at is a rule the model
        invented, so the quote gate applies here most of all.
        """
        chunks = _chunks(state, chunk_tokens)
        result = await run_structured(
            pipeline,
            task="world_build",
            prompt=registry.render(
                "world.derive_rules",
                source=_corpus(chunks),
                entities=", ".join(dict.fromkeys(entity["name"] for entity in state["entities"])),
            ),
            output=DerivedRules,
            temperature=_EXTRACTION_TEMPERATURE,
            seed=_EXTRACTION_SEED,
            fallback=lambda: DerivedRules(rules=[]),
            max_output_tokens=_CORPUS_OUTPUT_TOKENS,
            prompts=registry,
        )
        placed = _place(result.value.rules, chunks)
        _log.info(
            "world.rules_derived",
            count=len(placed.cited),
            uncited=len(placed.uncited),
            code_enforced=sum(1 for draft, _ in placed.cited if draft.enforced_by == "code"),
        )
        return {
            "rules": [
                WorldRule(**draft.model_dump(), provenance=(where,)).model_dump()
                for draft, where in placed.cited
            ],
            "uncited": placed.uncited,
        }

    async def request_clarification(state: WorldBuildState) -> WorldBuildUpdate:
        """Stop and name what was unclear, rather than building on a guess."""
        unclear = [
            entity["name"]
            for entity in state["entities"]
            if float(entity["confidence"]) < MIN_CONFIDENCE
        ]
        _log.info("world.clarification_requested", unclear=unclear)
        return {"status": "needs_clarification", "unclear": unclear or ["(nothing extracted)"]}

    async def generate_personas(state: WorldBuildState) -> WorldBuildUpdate:
        population = generate_population(
            PopulationConfig.model_validate(state.get("population_config") or {}),
            [Entity.model_validate(item) for item in state["entities"]],
            [Relationship.model_validate(item) for item in state["relationships"]],
        )
        return {
            "agent_profiles": [p.model_dump(mode="json") for p in population.profiles],
            "population_report": population.model_dump(mode="json", exclude={"profiles"}),
        }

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
            profiles=state.get("agent_profiles") or [],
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
                "agent_profiles": outcome.profiles,
                "population_report": {
                    **(state.get("population_report") or {}),
                    "report": diversity(
                        [AgentProfile.model_validate(p) for p in outcome.profiles]
                    ).model_dump(mode="json"),
                },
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
        "generate_personas": generate_personas,
        "extract_entities": extract_entities,
        "merge_entities": merge_entities,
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
        persona_keys=tuple(p["agent_id"] for p in state.get("agent_profiles") or []),
        entity_keys=tuple(entity_key(index, item) for index, item in enumerate(state["entities"])),
        relationship_keys=tuple(
            relationship_key(index, item) for index, item in enumerate(state["relationships"])
        ),
        rule_keys=tuple(rule_key(index, item) for index, item in enumerate(state["rules"])),
        rejected=tuple(state.get("rejected") or []),
    )


# ------------------------------------------------------------------ placing quotes


@dataclass(frozen=True, slots=True)
class _Placed[T]:
    """Drafts that could be cited, and the names of the ones that could not."""

    cited: list[tuple[T, Provenance]]
    uncited: list[str]


def _place[T: DraftEntity | DraftRelationship | DraftRule](
    drafts: Sequence[T], chunks: Sequence[Chunk]
) -> _Placed[T]:
    """Attach provenance by finding each draft's quote in the sources.

    A draft whose quote is nowhere in the text is **dropped**, not kept with an
    empty provenance: an item that survives with no citation is worse than a
    missing one, because the report would cite it and the citation would point
    nowhere. What is dropped is named in `uncited` rather than silently discarded.

    Dropped **per item**, and deliberately not raised as a semantic check for the
    repair loop. A batch-level gate was the first design and was wrong twice over:
    one bad quote out of eight would reject the batch, and the repair is a fresh
    generation, so the seven entities that were already right might come back
    different or not at all. Paying for two repairs to lose good extractions is a
    poor trade against dropping the one item nobody can cite. The prompt still
    asks for verbatim quotes; 4.6's ablation can measure whether asking twice
    would have been worth it.
    """
    cited: list[tuple[T, Provenance]] = []
    uncited: list[str] = []
    for draft in drafts:
        where = locate(draft.evidence, chunks)
        if where is None:
            uncited.append(_describe(draft))
        else:
            cited.append((draft, where))
    return _Placed(cited=cited, uncited=uncited)


def _describe(draft: DraftEntity | DraftRelationship | DraftRule) -> str:
    if isinstance(draft, DraftEntity):
        return draft.name
    if isinstance(draft, DraftRelationship):
        return f"{draft.source} {draft.type} {draft.target}"
    return draft.statement


def _as_chunk(payload: ChunkInput) -> Chunk:
    return Chunk(
        doc=payload["doc"], index=payload["index"], start=payload["start"], text=payload["text"]
    )


def _chunks(state: WorldBuildState, max_tokens: int = DEFAULT_MAX_TOKENS) -> list[Chunk]:
    """Recomputed rather than stored: a pure function of text already in state."""
    return chunk_sources(state["scenario"], state["documents"], max_tokens=max_tokens)


def _corpus(chunks: Sequence[Chunk]) -> str:
    """Every chunk, labelled, for the nodes that must see the whole thing at once.

    Overlap means a sentence can appear twice here; harmless for reading, and the
    alternative — reassembling the documents — would mean two code paths producing
    the text a quote is then located in.
    """
    return "\n\n".join(f"[{chunk.doc}#{chunk.index}]\n{chunk.text}" for chunk in chunks)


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


# --------------------------------------------------------------------- the graph


def dispatch_chunks(
    chunk_tokens: int = DEFAULT_MAX_TOKENS,
) -> Callable[[WorldBuildState], list[Send]]:
    """One extraction branch per chunk, decided from the text at run time.

    The same `Send` mechanism a simulation round uses for agents. The width here
    is how much the user pasted, which is exactly the kind of thing that cannot be
    drawn as a fixed graph.
    """

    def dispatch(state: WorldBuildState) -> list[Send]:
        return [
            Send(
                "extract_entities",
                ChunkInput(doc=chunk.doc, index=chunk.index, start=chunk.start, text=chunk.text),
            )
            for chunk in _chunks(state, chunk_tokens)
        ]

    return dispatch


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
    chunk_tokens: int = DEFAULT_MAX_TOKENS,
    embedder: Embedder | None = None,
    threshold: float = DEFAULT_THRESHOLD,
) -> Any:
    """Compile the pipeline.

    `cache_extraction` memoises the first node on its inputs, which makes
    iterating on the nodes below it free — the scenario text does not change
    while you are fixing rule derivation.

    `chunk_tokens` is how much text one extraction call is shown. It belongs here
    rather than in the chunker's defaults because the right answer depends on the
    model: the budget is set by where a model's recall of many small items starts
    to fall off, not by its context window.

    `embedder` is optional, and resolution degrades rather than failing without
    one: no embedder means the normalisation-only fold, which is what this graph
    did before Phase 4.3.

    A `checkpointer` is what makes the approval interrupt usable. Compiled
    without one the graph still pauses and still reports what it is waiting for,
    which is the trap: it looks like it worked, but there is nothing to resume
    from, so the extraction was paid for and thrown away. The service always
    supplies one.
    """
    nodes = build_nodes(pipeline, prompts, chunk_tokens, embedder, threshold)
    graph: StateGraph[WorldBuildState, None, WorldBuildState, WorldBuildState] = StateGraph(
        WorldBuildState
    )

    graph.add_node(
        "extract_entities",
        nodes["extract_entities"],
        cache_policy=CachePolicy(ttl=_EXTRACTION_TTL_SECONDS) if cache_extraction else None,
    )
    # Deferred: the draft world is every chunk's entities, so it must wait for the
    # last branch rather than the first (3.6 measures what that choice buys).
    graph.add_node("merge_entities", nodes["merge_entities"], defer=True)
    for name in ("extract_relations", "resolve_entities", "derive_rules", "generate_personas"):
        graph.add_node(name, nodes[name])
    graph.add_node("request_clarification", nodes["request_clarification"])
    graph.add_node("await_human_approval", nodes["await_human_approval"])
    graph.add_node("apply_review", nodes["apply_review"])

    graph.add_conditional_edges(START, dispatch_chunks(chunk_tokens), ["extract_entities"])
    graph.add_edge("extract_entities", "merge_entities")
    graph.add_conditional_edges("merge_entities", needs_clarification)
    graph.add_edge("extract_relations", "resolve_entities")
    graph.add_edge("resolve_entities", "derive_rules")
    graph.add_edge("derive_rules", "generate_personas")
    graph.add_edge("generate_personas", "await_human_approval")
    graph.add_edge("await_human_approval", "apply_review")
    graph.add_conditional_edges("apply_review", after_review)
    graph.add_edge("request_clarification", END)

    return graph.compile(
        cache=InMemoryCache() if cache_extraction else None, checkpointer=checkpointer
    )


def initial_build_state(
    scenario: str,
    documents: Sequence[str] = (),
    *,
    scenario_id: str = "",
    population: PopulationConfig | None = None,
) -> WorldBuildState:
    return WorldBuildState(
        population_config=(population or PopulationConfig()).model_dump(mode="json"),
        agent_profiles=[],
        population_report={},
        scenario_id=scenario_id,
        scenario=scenario,
        documents=list(documents),
        extracted=[],
        entities=[],
        relationships=[],
        rules=[],
        merges=[],
        status="extracting",
        review=None,
        provenance=[],
        rejected=[],
        uncited=[],
        forked_from=None,
    )
