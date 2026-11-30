"""Freeze imports at run start; publish private, cited learnings at completion.

Run-local repositories remain unchanged. Carry-over copies a bounded snapshot
into round zero, with prior-run citations in provenance rather than masquerading
as events of the current run. A manifest freezes even the empty/off case.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.distill import distill
from app.agents.middleware import LLMPipeline
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.domain.semantic import SemanticBatch
from app.infra.db import Database
from app.infra.models import RunMemorySeedRow, WorldRow
from app.infra.repositories.memories import MemoryRepository
from app.infra.repositories.semantic import WorldSemanticRepository
from app.llm.budget import call_context
from app.memory.write import Embedder

MAX_DISTILL_SOURCES = 30


async def _lock(session: AsyncSession, run_id: UUID) -> None:
    # Serialises duplicate starts/completions across processes. Transaction-scoped
    # so a crash releases it along with the uncommitted imports.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": int.from_bytes(run_id.bytes[:8], "big", signed=True)},
    )


def _roster(agents: Sequence[str]) -> list[str]:
    if not agents or len(set(agents)) != len(agents):
        raise ValueError("a run needs a nonempty, unique roster")
    return sorted(agents)


def _matches(seed: RunMemorySeedRow, world_id: UUID, agents: list[str]) -> None:
    if seed.world_id != world_id or seed.agents != agents:
        raise ValueError("run memory configuration is immutable")


class SemanticMemoryService:
    def __init__(self, db: Database, pipeline: LLMPipeline, *, embedder: Embedder | None) -> None:
        self._db = db
        self._pipeline = pipeline
        self._embedder = embedder

    async def prepare_run(
        self,
        *,
        run_id: UUID,
        world_id: UUID,
        agents: Sequence[str],
        carry_memory: bool = False,
        semantic_seed: Sequence[SemanticBatch] | None = None,
    ) -> int:
        roster = _roster(agents)
        if semantic_seed is not None:
            if not carry_memory or any(
                batch.world_id != world_id
                or batch.agent_id not in roster
                or batch.source_run_id == run_id
                for batch in semantic_seed
            ):
                raise ValueError("invalid frozen semantic seed")
            if len({batch.id for batch in semantic_seed}) != len(semantic_seed):
                raise ValueError("duplicate frozen semantic batch")
        async with self._db.session() as session:
            await _lock(session, run_id)
            seed = await session.get(RunMemorySeedRow, run_id)
            if seed is not None:
                _matches(seed, world_id, roster)
                if seed.carry_memory != carry_memory:
                    raise ValueError("carry_memory cannot change after a run starts")
                if semantic_seed is not None and sorted(seed.batch_ids) != sorted(
                    str(batch.id) for batch in semantic_seed
                ):
                    raise ValueError("frozen semantic batches cannot change after preparation")
                return 0
            if await session.get(WorldRow, world_id) is None:
                raise ValueError("semantic memory requires an approved world")
            batch_ids: list[str] = []
            written = 0
            for agent_id in roster:
                repository = MemoryRepository(
                    session, MemoryScope(run_id=run_id, agent_id=agent_id)
                )
                # Calling at round five would reset temporal meaning. Imported
                # knowledge must exist before any current-run observations.
                if await repository.count():
                    raise ValueError("prepare memory before writing any run memories")
                if not carry_memory:
                    continue
                batches = (
                    [batch for batch in semantic_seed if batch.agent_id == agent_id]
                    if semantic_seed is not None
                    else await WorldSemanticRepository(
                        session, world_id=world_id, agent_id=agent_id
                    ).recent(excluding_run=run_id)
                )
                memories: list[Memory] = []
                for batch in batches:
                    batch_ids.append(str(batch.id))
                    for index, fact in enumerate(batch.facts):
                        # Qualify in code too: a model cannot silently export an
                        # old price as an unqualified fact of a fresh world.
                        learning = f"Prior simulation learning: {fact.text}"
                        memories.append(
                            Memory(
                                id=uuid4(),
                                run_id=run_id,
                                agent_id=agent_id,
                                kind="semantic",
                                text=learning,
                                importance=fact.importance,
                                round=0,
                                valid_from=0,
                                dedupe_key=dedupe_key(agent_id, (f"{batch.id}:{index}",), learning),
                                provenance={
                                    "namespace": "world_semantic_memory",
                                    "world_id": str(world_id),
                                    "source_run_id": str(batch.source_run_id),
                                    "source_final_round": batch.final_round,
                                    "semantic_batch_id": str(batch.id),
                                    "source_memory_ids": [
                                        str(identifier) for identifier in fact.source_memory_ids
                                    ],
                                    "source_event_ids": list(fact.source_event_ids),
                                },
                            )
                        )
                inserted = await repository.add(memories)
                if inserted and self._embedder is not None:
                    vectors = await self._embedder.embed([memory.text for memory in inserted])
                    await repository.set_embeddings(
                        {
                            memory.id: vector
                            for memory, vector in zip(inserted, vectors, strict=True)
                        },
                        model=self._embedder.model,
                    )
                written += len(inserted)
            session.add(
                RunMemorySeedRow(
                    run_id=run_id,
                    world_id=world_id,
                    carry_memory=carry_memory,
                    agents=roster,
                    batch_ids=batch_ids,
                )
            )
            await session.commit()
            return written

    async def finish_run(
        self, *, run_id: UUID, world_id: UUID, agents: Sequence[str], final_round: int
    ) -> int:
        if final_round < 1:
            raise ValueError("distillation requires a completed round")
        roster = _roster(agents)
        written = 0
        async with self._db.session() as session:
            await _lock(session, run_id)
            seed = await session.get(RunMemorySeedRow, run_id)
            if seed is None:
                raise ValueError("prepare the run before distilling its learnings")
            _matches(seed, world_id, roster)
            for agent_id in roster:
                semantic = WorldSemanticRepository(session, world_id=world_id, agent_id=agent_id)
                previous = await semantic.from_run(run_id)
                if previous is not None:
                    if previous.final_round != final_round:
                        raise ValueError("a completed run's final round cannot change")
                    continue
                repository = MemoryRepository(
                    session, MemoryScope(run_id=run_id, agent_id=agent_id)
                )
                memories = await repository.as_of(final_round, limit=10_000)
                sources = sorted(
                    (memory for memory in memories if memory.kind != "semantic"),
                    key=lambda memory: (-memory.importance, -memory.round, memory.dedupe_key),
                )[:MAX_DISTILL_SOURCES]
                traced = []
                for memory in sources:
                    events = await repository.source_events(memory.id)
                    if events:
                        traced.append(memory.model_copy(update={"source_event_ids": events}))
                with call_context(run_id=run_id, agent_id=agent_id, round=final_round):
                    facts = await distill(self._pipeline, traced)
                batch = SemanticBatch(
                    id=uuid4(),
                    world_id=world_id,
                    source_run_id=run_id,
                    agent_id=agent_id,
                    final_round=final_round,
                    facts=facts,
                )
                if await semantic.add(batch):
                    written += len(facts)
            await session.commit()
        return written
