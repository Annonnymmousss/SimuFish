"""The memory write path: who saw what, said how, weighted, and reconciled.

One round of a simulation produces a handful of events. This turns them into
per-agent memories, and the order of operations is the design:

```
events ─▶ audience        who may remember this at all        (pure, domain/)
       ─▶ compress        event → one sentence, their voice   (pure, here)
       ─▶ importance      one model call per (round, archetype)
       ─▶ reconcile       against each agent's near neighbours (one call per candidate)
       ─▶ write           one transaction, chunked inserts, dedupe key arbitrates
```

Four decisions worth reading before the code:

* **Compression is deterministic, not a model call.** The roadmap's pitfall list
  warns against embedding raw events; it does not follow that prose must be
  generated. The event already carries a one-sentence summary written by whatever
  resolved it, so turning that into an observation is a change of grammatical
  person — "Beta Payroll cut its price" becomes "I cut my price" for Beta and
  stays as it is for everyone else. Spending a model call on that would buy
  nothing and cost determinism, and a replayed round has to produce the same
  text or its dedupe key changes and the replay writes duplicates.

* **Importance is scored per `(round, archetype)`, not per agent.** A price cut
  means the same thing to all four SMB buyers, so scoring it four times costs
  four times as much for the same answer. With 16 agents over 4 archetypes that
  is a 4x saving, and the roadmap's exit criterion asks for at most one call per
  round per archetype — which is why the scorer here takes a *batch* of
  observations and returns a score for each, rather than being called in a loop.

* **Reconciliation is the only per-candidate call, and it needs retrieval.**
  Deciding whether a new observation adds to, replaces, contradicts or merely
  repeats what an agent already believes is exactly the judgement a model is for,
  and it cannot be made without the agent's near neighbours — which is why this
  runs after 5.3's `nearest()` exists rather than before.

* **The scope never travels as an argument.** The writer is handed a factory that
  builds a repository for one `(run, agent)` and calls it once per agent. The
  alternative — one repository plus an agent id on every call — is the design
  5.1 rejected, and it would be reintroduced here, in the one component that
  touches every agent in the same breath.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol
from uuid import UUID, uuid4

from app.core.logging import get_logger
from app.domain.events import Event, audience_for
from app.domain.memory import (
    MAX_MEMORY_CHARS,
    LinkKind,
    Memory,
    MemoryScope,
    dedupe_key,
)

_log = get_logger("app.memory.write")

#: What reconciliation can decide about a candidate observation.
#:
#: * `ADD`    — new information; store it.
#: * `UPDATE` — a better version of something already held; store it and close
#:              the old one, so the past stays answerable rather than erased.
#: * `DELETE` — the old memory is now known to be false; close it and store the
#:              correction. Distinct from UPDATE in *why*, which is recorded.
#: * `NOOP`   — already known; store nothing.
Decision = Literal["ADD", "UPDATE", "DELETE", "NOOP"]

#: How close a neighbour must be before reconciliation is even asked. Above this
#: distance the candidate is unrelated to anything held, and a model call to
#: confirm that would be a call per observation for an answer the geometry
#: already gave. Cosine distance; 5.3 measured real embeddings at a median of
#: 0.49 between unrelated sentences and 0.30 to a nearest neighbour.
RECONCILE_DISTANCE = 0.35
#: How many neighbours reconciliation sees. Enough to spot a contradiction,
#: few enough to keep the prompt short.
RECONCILE_NEIGHBOURS = 5


@dataclass(frozen=True)
class Scored:
    """An importance score with the reason that justified it."""

    score: int
    reason: str


@dataclass(frozen=True)
class Reconciliation:
    """What to do with one candidate, and why — the reason is stored."""

    decision: Decision
    reason: str
    #: Which held memory this supersedes. Required for UPDATE and DELETE.
    target_id: UUID | None = None


class ImportanceScorer(Protocol):
    """Scores a whole round's observations for one archetype in one call."""

    async def score(self, archetype: str, observations: Sequence[str]) -> list[Scored]: ...


class Reconciler(Protocol):
    """Decides what a candidate observation does to what is already held."""

    async def decide(
        self, candidate: str, neighbours: Sequence[tuple[Memory, float]]
    ) -> Reconciliation: ...


class MemoryStore(Protocol):
    """The slice of the repository the write path needs, for one agent.

    A protocol rather than the class, so this module stays free of SQLAlchemy and
    the whole path can be exercised without a database.
    """

    @property
    def scope(self) -> MemoryScope: ...

    async def add(self, memories: Sequence[Memory]) -> list[Memory]: ...

    async def nearest(
        self, embedding: Sequence[float], *, limit: int = 10
    ) -> list[tuple[Memory, float]]: ...

    async def close(
        self, memory_id: UUID, *, at_round: int, superseded_by: UUID | None
    ) -> bool: ...

    async def set_embeddings(
        self, vectors: Mapping[UUID, Sequence[float]], *, model: str
    ) -> int: ...

    async def link(
        self, source_id: UUID, target_id: UUID, kind: LinkKind, *, reason: str = ""
    ) -> object | None: ...


class Embedder(Protocol):
    @property
    def model(self) -> str: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


@dataclass
class WriteResult:
    """What one round's write actually did, for the inspector and the tests."""

    written: int = 0
    skipped_duplicate: int = 0
    decisions: dict[Decision, int] = field(default_factory=dict)
    superseded: int = 0
    scored_calls: int = 0

    def record(self, decision: Decision) -> None:
        self.decisions[decision] = self.decisions.get(decision, 0) + 1


# ------------------------------------------------------------------ compression


def compress(event: Event, viewer: str) -> str:
    """One sentence, in the viewer's voice, with its subjects still named.

    Two things are deliberately preserved. **Entity names**: an observation that
    says "a competitor cut prices" cannot later be connected to Beta Payroll, so
    the summary's nouns survive verbatim — resolution in Phase 4 went to some
    trouble to make those names canonical. **The event id**, which travels in the
    memory's `source_event_ids` rather than in the prose, because it belongs to
    provenance and would otherwise be embedded as if it were meaning.

    The actor's own view is rewritten into the first person. This is not
    decoration: "I cut my price last round" and "Beta cut its price last round"
    license different reasoning, and an agent that reads its own actions in the
    third person has no way to tell which of the sixteen actors it is.
    """
    sentence = " ".join(event.summary.split())
    if event.actor_id == viewer:
        sentence = f"I did this: {sentence}"
    if event.visibility == "dm":
        sentence = f"Privately: {sentence}"
    return sentence[:MAX_MEMORY_CHARS]


def observations_for(
    events: Sequence[Event], roster: Mapping[str, str]
) -> dict[str, list[tuple[Event, str]]]:
    """Per agent, the events it is entitled to and the sentence it would store.

    Keyed by agent so the rest of the path can work one namespace at a time, and
    computed in one pass so the audience rule is applied exactly once per event
    rather than once per agent per event.
    """
    per_agent: dict[str, list[tuple[Event, str]]] = {agent: [] for agent in roster}
    for event in events:
        for viewer in sorted(audience_for(event, roster.keys())):
            per_agent[viewer].append((event, compress(event, viewer)))
    return per_agent


# ------------------------------------------------------------------- the writer


class MemoryWriter:
    """Turns a round's events into per-agent memories, in one transaction.

    The transaction is the caller's: this writes and never commits, so a round's
    memories, the links between them and the closures that reconciliation
    decided all land together or not at all. A half-written round would leave an
    agent believing a correction without the thing it corrected.
    """

    def __init__(
        self,
        store_for: Callable[[MemoryScope], MemoryStore],
        *,
        embedder: Embedder | None,
        scorer: ImportanceScorer,
        reconciler: Reconciler | None = None,
    ) -> None:
        self._store_for = store_for
        self._embedder = embedder
        self._scorer = scorer
        self._reconciler = reconciler

    async def write_round(
        self,
        *,
        run_id: UUID,
        round_number: int,
        events: Sequence[Event],
        roster: Mapping[str, str],
    ) -> WriteResult:
        """Write what every agent in `roster` took away from `events`.

        `roster` maps agent id to archetype, because importance is scored per
        archetype and the writer is the only component that knows both.
        """
        result = WriteResult()
        if not events or not roster:
            return result

        per_agent = observations_for(events, roster)
        scores = await self._score(per_agent, roster, result)

        for agent_id, archetype in sorted(roster.items()):
            seen = per_agent.get(agent_id, [])
            if not seen:
                continue
            scope = MemoryScope(run_id=run_id, agent_id=agent_id)
            await self._write_agent(
                self._store_for(scope),
                scope=scope,
                round_number=round_number,
                seen=seen,
                archetype=archetype,
                scores=scores,
                result=result,
            )
        _log.info(
            "memory.round_written",
            run_id=str(run_id),
            round=round_number,
            agents=len(roster),
            written=result.written,
            duplicates=result.skipped_duplicate,
            superseded=result.superseded,
            decisions=result.decisions,
            scoring_calls=result.scored_calls,
        )
        return result

    async def _score(
        self,
        per_agent: dict[str, list[tuple[Event, str]]],
        roster: Mapping[str, str],
        result: WriteResult,
    ) -> dict[tuple[str, str], Scored]:
        """One call per archetype, keyed by `(archetype, sentence)`.

        Two agents of the same archetype that saw the same event produce the same
        sentence, so the key collapses them and the model is asked once. The
        exit criterion — at most one scoring call per round per archetype — is
        therefore a property of this function, and `scored_calls` reports it.
        """
        wanted: dict[str, list[str]] = {}
        for agent_id, archetype in roster.items():
            for _, sentence in per_agent.get(agent_id, []):
                bucket = wanted.setdefault(archetype, [])
                if sentence not in bucket:
                    bucket.append(sentence)

        scores: dict[tuple[str, str], Scored] = {}
        for archetype, sentences in sorted(wanted.items()):
            scored = await self._scorer.score(archetype, sentences)
            result.scored_calls += 1
            for sentence, value in zip(sentences, scored, strict=True):
                scores[(archetype, sentence)] = value
        return scores

    async def _write_agent(
        self,
        store: MemoryStore,
        *,
        scope: MemoryScope,
        round_number: int,
        seen: Sequence[tuple[Event, str]],
        archetype: str,
        scores: Mapping[tuple[str, str], Scored],
        result: WriteResult,
    ) -> None:
        candidates: list[Memory] = []
        reconciliations: dict[str, Reconciliation] = {}

        for event, sentence in seen:
            scored = scores.get((archetype, sentence), Scored(score=5, reason="unscored"))
            key = dedupe_key(scope.agent_id, (event.id,), sentence)
            decision = await self._reconcile(store, sentence)
            result.record(decision.decision)
            if decision.decision == "NOOP":
                continue
            reconciliations[key] = decision
            candidates.append(
                Memory(
                    id=uuid4(),
                    run_id=scope.run_id,
                    agent_id=scope.agent_id,
                    kind="observation",
                    text=sentence,
                    importance=scored.score,
                    round=round_number,
                    source_event_ids=(event.id,),
                    provenance={
                        "event_type": event.type,
                        "visibility": event.visibility,
                        "actor_id": event.actor_id,
                        "importance_reason": scored.reason,
                        "decision": decision.decision,
                        "decision_reason": decision.reason,
                    },
                    valid_from=round_number,
                    embedding_model=self._embedder.model if self._embedder else None,
                    dedupe_key=key,
                )
            )

        if not candidates:
            return
        written = await store.add(candidates)
        result.written += len(written)
        result.skipped_duplicate += len(candidates) - len(written)
        await self._embed(store, written)

        # Closures happen only for memories that were actually inserted. A
        # duplicate means this round already ran: the supersession it decided
        # was applied then, and applying it again would move `valid_to` forward
        # to a round in which the memory was no longer being replaced.
        for memory in written:
            decision = reconciliations[memory.dedupe_key]
            if decision.decision not in ("UPDATE", "DELETE") or decision.target_id is None:
                continue
            if await store.close(
                decision.target_id, at_round=round_number, superseded_by=memory.id
            ):
                result.superseded += 1
                await store.link(
                    memory.id,
                    decision.target_id,
                    "contradicts" if decision.decision == "DELETE" else "merged_into",
                    reason=decision.reason,
                )

    async def _reconcile(self, store: MemoryStore, sentence: str) -> Reconciliation:
        """Ask only when there is something to reconcile against.

        No reconciler, no embedder, or no near neighbour all mean the same thing
        for the decision — nothing is being contradicted — and they are all
        cheaper to answer here than with a model call.
        """
        if self._reconciler is None or self._embedder is None:
            return Reconciliation(decision="ADD", reason="no reconciler configured")
        [vector] = await self._embedder.embed([sentence])
        neighbours = [
            (memory, distance)
            for memory, distance in await store.nearest(vector, limit=RECONCILE_NEIGHBOURS)
            if distance <= RECONCILE_DISTANCE
        ]
        if not neighbours:
            return Reconciliation(decision="ADD", reason="nothing held is close enough to conflict")
        return await self._reconciler.decide(sentence, neighbours)

    async def _embed(self, store: MemoryStore, written: Sequence[Memory]) -> None:
        """One embed call for the whole agent's batch, never one per memory.

        5.2 measured 165 texts a second at batch one against 383 at batch
        thirty-two, so the batching is worth more than it looks.
        """
        if self._embedder is None or not written:
            return
        vectors = await self._embedder.embed([memory.text for memory in written])
        await store.set_embeddings(
            {memory.id: vector for memory, vector in zip(written, vectors, strict=True)},
            model=self._embedder.model,
        )
