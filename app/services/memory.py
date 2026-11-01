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

from collections.abc import Sequence
from uuid import UUID

from app.agents.importance import BatchImportanceScorer
from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.reconcile import LLMReconciler
from app.core.logging import get_logger
from app.domain.events import Event
from app.domain.memory import MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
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
