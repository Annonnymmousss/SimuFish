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

from collections.abc import Callable, Sequence
from uuid import UUID

from app.agents.graph.reflection import build_reflection_graph, initial_state
from app.agents.importance import BatchImportanceScorer
from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.reconcile import LLMReconciler
from app.core.logging import get_logger
from app.domain.events import Event
from app.domain.memory import Memory, MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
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
