"""The memory service: one transaction per round, and who gets handed what.

The writer in `app/memory/write.py` knows the order of operations; this knows
where the pieces come from. Three things are decided here and nowhere else:

* **The transaction boundary is a round.** Everything a round produces — the
  memories, the embeddings attached to them, the closures reconciliation decided
  and the links recording why — commits together or not at all. A half-written
  round is the worst available outcome: an agent holding a correction without the
  thing it corrected, or a memory closed by a supersession that was rolled back
  and so superseded by nothing.

* **One repository per agent, built here.** `MemoryRepository` takes its scope at
  construction (5.1), so the writer is handed a factory rather than a repository.
  That keeps the one component which legitimately touches all sixteen agents from
  becoming the reason the scope is a parameter again.

* **The write path degrades rather than failing a run.** No embedder means no
  reconciliation — there is nothing to find neighbours with — so observations are
  stored unreconciled and the run continues. That is the same choice `/readyz`
  already reports as `degraded`, applied here: a simulation with slightly noisier
  memory is worth more than no simulation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from uuid import UUID, uuid4

from app.agents.consolidate import compact_span
from app.agents.contradict import LLMClassifier
from app.agents.core_memory import update_core
from app.agents.graph.reflection import build_reflection_graph, initial_state
from app.agents.importance import BatchImportanceScorer
from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.reconcile import LLMReconciler
from app.agents.tools import ToolBelt
from app.agents.tools.core_memory import core_memory_tools
from app.core.logging import get_logger
from app.domain.events import Event
from app.domain.memory import CoreMemory, Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.infra.repositories.tool_calls import PostgresToolCallLog
from app.llm.budget import call_context
from app.memory.beliefs import BeliefChange, apply_evidence
from app.memory.consolidation import (
    DEFAULT_COMPACTION_WINDOW,
    DUPLICATE_DISTANCE,
    Candidate,
    ConsolidationResult,
    plan_compaction,
    plan_merges,
)
from app.memory.contradiction import (
    CONTRADICTION_DISTANCE,
    Classifier,
    Invalidation,
    candidates_for_contradiction,
    shares_subject,
)
from app.memory.decay import (
    ACCESS_BOOST,
    IDLE_LAMBDA,
    MIN_DECAY,
    AccessLog,
)
from app.memory.reflection import (
    DEFAULT_CADENCE_ROUNDS,
    DEFAULT_IMPORTANCE_THRESHOLD,
    ReflectionTrigger,
    accumulated_importance,
    should_reflect,
)
from app.memory.retrieval import RetrievalRequest, Retriever
from app.memory.write import Embedder, MemoryStore, MemoryWriter, WriteResult

_log = get_logger("app.services.memory")


class MemoryService:
    """Writes a round's memories for every agent in the roster."""

    def __init__(
        self,
        db: Database,
        pipeline: LLMPipeline,
        *,
        embedder: Embedder | None,
        prompts: PromptRegistry | None = None,
    ) -> None:
        self._db = db
        self._embedder = embedder
        registry = prompts or PromptRegistry()
        self._pipeline = pipeline
        self._scorer = BatchImportanceScorer(pipeline, prompts=registry)
        # No embedder, no neighbours to reconcile against, so no reconciler: the
        # writer then stores every observation, which is the degraded behaviour
        # rather than a silent change of policy.
        self._reconciler = LLMReconciler(pipeline, prompts=registry) if embedder else None

    async def write_round(
        self,
        *,
        run_id: UUID,
        round_number: int,
        events: Sequence[Event],
        roster: dict[str, str],
    ) -> WriteResult:
        """One round, one transaction. `roster` maps agent id to archetype."""
        async with self._db.session() as session:

            def store_for(scope: MemoryScope) -> MemoryStore:
                return MemoryRepository(session, scope)

            writer = MemoryWriter(
                store_for,
                embedder=self._embedder,
                scorer=self._scorer,
                reconciler=self._reconciler,
            )
            result = await writer.write_round(
                run_id=run_id,
                round_number=round_number,
                events=events,
                roster=roster,
            )
            await session.commit()
        return result

    async def read_core_memory(self, *, run_id: UUID, agent_id: str) -> CoreMemory:
        async with self._db.session() as session:
            return await MemoryRepository(
                session, MemoryScope(run_id=run_id, agent_id=agent_id)
            ).core_memory()

    # ------------------------------------------------------------- reflection

    async def reflection_due(
        self,
        *,
        run_id: UUID,
        agent_id: str,
        round_number: int,
        cadence: int = DEFAULT_CADENCE_ROUNDS,
        threshold: int = DEFAULT_IMPORTANCE_THRESHOLD,
    ) -> ReflectionTrigger:
        """Whether this agent should reflect now, read from what it holds.

        The last reflection round comes from the memories themselves rather than
        from a counter kept elsewhere: a replayed or forked run then asks the
        same question of the same rows and gets the same answer, where a counter
        in graph state would have to be forked correctly too.
        """
        scope = MemoryScope(run_id=run_id, agent_id=agent_id)
        async with self._db.session() as session:
            held = await MemoryRepository(session, scope).as_of(round_number, limit=10_000)
        reflections = [memory.round for memory in held if memory.kind == "reflection"]
        last = max(reflections) if reflections else None
        return should_reflect(
            round_number=round_number,
            last_reflection_round=last,
            importance_since=accumulated_importance(held, since_round=last or 0),
            cadence=cadence,
            threshold=threshold,
        )

    async def reflect(
        self,
        *,
        run_id: UUID,
        agent_id: str,
        archetype: str,
        round_number: int,
        retriever_for: Callable[[MemoryScope], Retriever],
        maintain_core: bool = True,
    ) -> list[Memory]:
        """Run the reflection loop for one agent and return what it wrote.

        **One transaction for the write, not for the whole loop.** The loop makes
        two to four model calls, and holding a Postgres transaction open across
        them would pin a connection for seconds at a time — sixteen agents would
        exhaust the pool. The reflections and their links still land atomically,
        which is the part that has to be: a reflection without its sources is an
        assertion.
        """
        scope = MemoryScope(run_id=run_id, agent_id=agent_id)
        async with self._db.session() as session:
            recent = await MemoryRepository(session, scope).as_of(round_number, limit=64)

        async def recall(question: str, as_of: int) -> list[Memory]:
            retriever = retriever_for(scope)
            found = await retriever.retrieve(RetrievalRequest(query=question, as_of_round=as_of))
            return [result.memory for result in found]

        async def write(memories: Sequence[Memory], links: dict[UUID, list[UUID]]) -> list[Memory]:
            if not memories:
                return []
            async with self._db.session() as session:
                repository = MemoryRepository(session, scope)
                stored = await repository.add(memories)
                if self._embedder is not None and stored:
                    vectors = await self._embedder.embed([item.text for item in stored])
                    await repository.set_embeddings(
                        dict(zip([item.id for item in stored], vectors, strict=True)),
                        model=self._embedder.model,
                    )
                for memory in stored:
                    for source in links.get(memory.id, ()):
                        await repository.link(
                            memory.id, source, "derived_from", reason="reflection"
                        )
                await session.commit()
            if stored and maintain_core:
                core = await self.read_core_memory(run_id=run_id, agent_id=agent_id)
                belt = ToolBelt(
                    core_memory_tools(self._db),
                    log=PostgresToolCallLog(self._db),
                    db=self._db,
                )
                with call_context(run_id=run_id, agent_id=agent_id, round=round_number):
                    await update_core(self._pipeline, core=core, reflections=stored, belt=belt)
            return stored

        graph = build_reflection_graph(self._pipeline, recall=recall, write=write)
        final = await graph.ainvoke(
            initial_state(
                run_id=run_id,
                scope_agent=agent_id,
                archetype=archetype,
                round_number=round_number,
                recent=recent,
            )
        )
        written = [str(item.get("id")) for item in final["written"] if item.get("id")]
        _log.info(
            "memory.reflected",
            run_id=str(run_id),
            agent_id=agent_id,
            round=round_number,
            questions=len(final["questions"]),
            insights=len(written),
        )
        async with self._db.session() as session:
            repository = MemoryRepository(session, scope)
            stored: list[Memory] = []
            for value in written:
                memory = await repository.get(UUID(value))
                if memory is not None:
                    stored.append(memory)
            return stored

    # ---------------------------------------------------------- consolidation

    async def consolidate(
        self,
        *,
        run_id: UUID,
        agent_id: str,
        archetype: str,
        round_number: int,
        threshold: float = DUPLICATE_DISTANCE,
        window: int = DEFAULT_COMPACTION_WINDOW,
    ) -> ConsolidationResult:
        """Merge duplicates and compact old rounds for one agent.

        Merges first, then compaction. The order is load-bearing: compacting
        before merging would write a summary that counted the same fact three
        times, and the summary is what later rounds read.

        Two transactions, not one. The merge is pure SQL and commits
        immediately; compaction needs a model call, and holding a transaction
        across it would pin a connection for seconds with sixteen agents waiting.
        Neither half depends on the other having committed — a merge that lands
        without a summary is simply a smaller memory, and a summary without the
        merge is one written from slightly more rows.
        """
        scope = MemoryScope(run_id=run_id, agent_id=agent_id)
        result = ConsolidationResult()

        async with self._db.session() as session:
            repository = MemoryRepository(session, scope)
            rows = await repository.candidates_for_consolidation(as_of_round=round_number)
            candidates = [
                Candidate(
                    id=row.id,
                    round=row.round,
                    importance=row.importance,
                    kind=row.kind,
                    text=row.text,
                    source_events=tuple(row.source_event_ids),
                )
                for row in rows
            ]
            pairs = await repository.duplicate_pairs(threshold=threshold)
            for plan in plan_merges(pairs, candidates, threshold=threshold):
                absorbed = await repository.absorb(
                    plan.survivor,
                    plan.duplicates,
                    at_round=round_number,
                    source_events=plan.source_events,
                    reason=plan.reason,
                )
                if absorbed:
                    result.merged += 1
                    result.duplicates_closed += absorbed
            await session.commit()

        # Re-read: the merge closed rows, and compacting a row that was just
        # superseded would write a summary covering a memory retrieval no longer
        # returns.
        async with self._db.session() as session:
            rows = await MemoryRepository(session, scope).candidates_for_consolidation(
                as_of_round=round_number
            )
        candidates = [
            Candidate(
                id=row.id,
                round=row.round,
                importance=row.importance,
                kind=row.kind,
                text=row.text,
                source_events=tuple(row.source_event_ids),
            )
            for row in rows
        ]
        compaction = plan_compaction(candidates, as_of_round=round_number, window=window)
        if compaction is None:
            result.notes.append("nothing old enough or numerous enough to compact")
            _log.info(
                "memory.consolidated",
                run_id=str(run_id),
                agent_id=agent_id,
                round=round_number,
                merged=result.merged,
                duplicates_closed=result.duplicates_closed,
                summaries=0,
            )
            return result

        by_id = {candidate.id: candidate for candidate in candidates}
        summary = await compact_span(
            self._pipeline,
            archetype=archetype,
            first_round=compaction.first_round,
            last_round=compaction.last_round,
            lines=[
                f"(round {by_id[memory_id].round}) {by_id[memory_id].text}"
                for memory_id in compaction.memory_ids
            ],
        )
        if summary is None:
            result.notes.append("the span could not be summarised faithfully; left as it was")
            return result

        async with self._db.session() as session:
            repository = MemoryRepository(session, scope)
            memory = Memory(
                id=uuid4(),
                run_id=run_id,
                agent_id=agent_id,
                kind="summary",
                text=summary.summary,
                # The highest importance in the span: a summary standing in for
                # something critical has to be retrievable as readily as the
                # thing it replaced.
                importance=max(
                    (by_id[memory_id].importance for memory_id in compaction.memory_ids), default=5
                ),
                round=round_number,
                source_event_ids=compaction.source_events,
                provenance={
                    "compacted_rounds": [compaction.first_round, compaction.last_round],
                    "compacted_count": compaction.size,
                    "kept": summary.kept,
                },
                valid_from=compaction.first_round,
                dedupe_key=dedupe_key(
                    agent_id,
                    tuple(str(memory_id) for memory_id in compaction.memory_ids),
                    summary.summary,
                ),
            )
            written = await repository.add([memory])
            if not written:
                # The dedupe key covers the memories the summary spans, so a
                # replayed consolidation collides with its own earlier summary.
                result.notes.append("this span was already compacted")
                return result
            stored = written[0]
            if self._embedder is not None:
                [vector] = await self._embedder.embed([stored.text])
                await repository.set_embeddings({stored.id: vector}, model=self._embedder.model)
            for memory_id in compaction.memory_ids:
                # `derived_from`, not `merged_into`: the summary is *drawn
                # from* the originals rather than having absorbed them, and
                # they stay on disk and reachable through this link.
                await repository.link(stored.id, memory_id, "derived_from", reason="compaction")
                # And offloaded: closed as of this round, so retrieval reads
                # the summary instead of the span while an as-of query about
                # an earlier round still returns the detail.
                #
                # Leaving them open was the first implementation and it
                # cannot work: the summary is an extra row, so compaction
                # *raised* the retrievable count by one and measured a 19%
                # reduction against a 25% criterion. "Offloading, not
                # deletion" means out of the retrieval set, not merely still
                # on disk.
                await repository.close(memory_id, at_round=round_number, superseded_by=stored.id)
            await session.commit()
            result.summaries_written = 1
            result.compacted = compaction.size

        _log.info(
            "memory.consolidated",
            run_id=str(run_id),
            agent_id=agent_id,
            round=round_number,
            merged=result.merged,
            duplicates_closed=result.duplicates_closed,
            summaries=result.summaries_written,
            compacted=result.compacted,
        )
        return result

    # ------------------------------------------------- bi-temporal invalidation

    async def invalidate_contradicted(
        self,
        *,
        run_id: UUID,
        agent_id: str,
        round_number: int,
        incoming: Sequence[Memory],
        entities: Sequence[str] = (),
        classifier: Classifier | None = None,
    ) -> list[Invalidation]:
        """Retire the facts this round's memories contradict.

        Returns one `Invalidation` per retired fact, which the caller puts on the
        timeline — `fact_invalidated` is one of the few things in a run a human
        can check at a glance, and "the price this agent believed changed at
        round 7" is exactly the kind of claim a report has to be able to defend.

        **Nothing is deleted.** The predecessor's `valid_to` becomes this round
        and a `contradicts` link records which memory retired it, so `as_of(3)`,
        `as_of(7)` and `as_of(12)` each answer with what the agent believed
        *then*. That is what 5.1's two clocks were for, and the exit criterion
        this subphase is measured by.

        Runs after the write rather than inside it: the successor has to exist
        before anything can point at it, and the classifier makes a model call
        per candidate, which has no business inside the transaction that wrote
        the round.
        """
        if not incoming or self._embedder is None:
            return []
        judge = classifier or LLMClassifier(self._pipeline)
        scope = MemoryScope(run_id=run_id, agent_id=agent_id)
        invalidations: list[Invalidation] = []

        for memory in incoming:
            [vector] = await self._embedder.embed([memory.text])
            async with self._db.session() as session:
                neighbours = await MemoryRepository(session, scope).nearest(
                    vector, limit=12, as_of_round=round_number
                )
            candidates = [
                (held, gap)
                for held, gap in neighbours
                # A memory never contradicts itself, and this round's own writes
                # are already in the store by the time this runs.
                if held.id != memory.id
            ]
            for held in candidates_for_contradiction(
                memory.text,
                candidates,
                entities=entities,
                distance=CONTRADICTION_DISTANCE,
            ):
                verdict = await judge.classify(held.text, memory.text)
                if verdict.classification != "contradicts":
                    continue
                async with self._db.session() as session:
                    repository = MemoryRepository(session, scope)
                    closed = await repository.close(
                        held.id, at_round=round_number, superseded_by=memory.id
                    )
                    if closed:
                        await repository.link(
                            memory.id, held.id, "contradicts", reason=verdict.reason
                        )
                    await session.commit()
                if not closed:
                    continue
                invalidations.append(
                    Invalidation(
                        agent_id=agent_id,
                        round=round_number,
                        retired_id=held.id,
                        retired_text=held.text,
                        successor_id=memory.id,
                        successor_text=memory.text,
                        reason=verdict.reason,
                    )
                )
                _log.info(
                    "memory.fact_invalidated",
                    run_id=str(run_id),
                    agent_id=agent_id,
                    round=round_number,
                    retired=str(held.id),
                    successor=str(memory.id),
                    reason=verdict.reason,
                )
                # One contradiction per incoming memory. A new fact replaces the
                # one claim it supersedes; retiring several at once is how a
                # single mis-classification empties an agent's memory of a
                # subject.
                break
        return invalidations

    # ------------------------------------------------------ belief revision

    async def revise_beliefs(
        self,
        *,
        run_id: UUID,
        agent_id: str,
        round_number: int,
        evidence: Sequence[Memory],
        entities: Sequence[str] = (),
        skepticism: float = 0.5,
        trust: Mapping[str, float] | None = None,
        classifier: Classifier | None = None,
    ) -> list[BeliefChange]:
        """Move this agent's convictions in light of what it just learned.

        Only beliefs about the **same subject** are considered, by the same
        scoping 7.3 uses: a memory about Beta's price has no bearing on a belief
        about Gamma's support quality, and asking a model otherwise is a call per
        pair for an answer the names already gave.

        `trust` maps a source actor to how much weight its word carries. 6.3
        measured that weighting *retrieval* this way made ranking worse; here the
        same signal is right, because how much a claim should move a conviction
        genuinely does depend on who said it. Relevance and credibility are not
        the same property, which is why the two subphases reach opposite
        conclusions about the same table.

        Returns one `BeliefChange` per revision for the timeline. A belief whose
        confidence moves less than `MIN_STEP` is not written and not reported —
        evidence that shifts a conviction by under two points is not worth a row
        or a marker.
        """
        if not evidence:
            return []
        judge = classifier or LLMClassifier(self._pipeline)
        affinity = dict(trust or {})
        scope = MemoryScope(run_id=run_id, agent_id=agent_id)
        changes: list[BeliefChange] = []

        async with self._db.session() as session:
            held_beliefs = await MemoryRepository(session, scope).beliefs()
        if not held_beliefs:
            return []

        for memory in evidence:
            if memory.scope != scope or memory.round > round_number:
                raise ValueError("belief evidence must belong to this agent and not a future round")
            async with self._db.session() as session:
                original = await MemoryRepository(session, scope).get(memory.id)
            if original != memory:
                raise ValueError("belief evidence must match a stored memory")
            for belief in held_beliefs:
                if memory.id in belief.evidence_memory_ids:
                    continue
                claim = f"{belief.subject} {belief.predicate} {belief.object}"
                if not shares_subject(memory.text, claim, entities):
                    continue
                verdict = await judge.classify(claim, memory.text)
                if verdict.classification == "unrelated":
                    continue
                source = str(memory.provenance.get("actor_id") or "")
                async with self._db.session() as session:
                    repository = MemoryRepository(session, scope)
                    current = await repository.belief_for_update(belief.id)
                    if current is None:
                        continue
                    updated, change = apply_evidence(
                        current,
                        memory,
                        direction=verdict.classification,
                        trust=affinity.get(source, 0.5),
                        skepticism=skepticism,
                        reason=verdict.reason,
                    )
                    if updated is current:
                        continue
                    updated = updated.model_copy(update={"updated_round": round_number})
                    await repository.upsert_belief(updated)
                    if change is not None:
                        change = replace(change, round=round_number)
                        await repository.record_belief_event(
                            change.as_event(run_id=run_id, belief_id=updated.id)
                        )
                    await session.commit()
                # The evidence list grew even if the confidence could not move —
                # a saturated belief still accumulates what bears on it, which
                # is what the calibration check reads.
                held_beliefs = [
                    updated if other.id == belief.id else other for other in held_beliefs
                ]
                if change is None:
                    continue
                changes.append(change)
                _log.info(
                    "memory.belief_changed",
                    run_id=str(run_id),
                    agent_id=agent_id,
                    round=round_number,
                    subject=belief.subject,
                    predicate=belief.predicate,
                    before=round(change.before, 3),
                    after=round(change.after, 3),
                    stance_flipped=change.stance_flipped,
                )
        return changes

    # --------------------------------------------------------- decay & access

    async def settle_round(
        self,
        *,
        run_id: UUID,
        agent_id: str,
        round_number: int,
        accesses: AccessLog | None = None,
    ) -> tuple[int, int]:
        """Flush a round's retrievals and recompute decay for this agent.

        Returns `(rows whose access counts moved, rows whose decay was
        recomputed)`.

        Called at the end of a round, by the fan-in that already exists for
        cross-agent bookkeeping (3.6). Two statements, in that order and for
        different reasons:

        * **the access flush** applies what retrieval buffered, which keeps the
          write off the critical path of a turn — 128 single-row updates a round
          would each be a round trip inside the window an agent is waiting on.
        * **the decay pass** then recomputes *every* memory, because a memory
          decays by **not** being retrieved and nothing touches an unretrieved
          row. Without the second statement decay would only ever be
          recalculated for memories that were used, which is precisely backwards.
        """
        scope = MemoryScope(run_id=run_id, agent_id=agent_id)
        pending = accesses.pending() if accesses is not None else {}
        async with self._db.session() as session:
            repository = MemoryRepository(session, scope)
            touched = await repository.record_access(
                pending,
                as_of_round=round_number,
                lam=IDLE_LAMBDA,
                boost=ACCESS_BOOST,
                floor=MIN_DECAY,
            )
            decayed = await repository.decay_for_all(
                as_of_round=round_number,
                lam=IDLE_LAMBDA,
                boost=ACCESS_BOOST,
                floor=MIN_DECAY,
            )
            await session.commit()
        if accesses is not None:
            accesses.clear()
        _log.info(
            "memory.round_settled",
            run_id=str(run_id),
            agent_id=agent_id,
            round=round_number,
            accessed=touched,
            decayed=decayed,
        )
        return touched, decayed
