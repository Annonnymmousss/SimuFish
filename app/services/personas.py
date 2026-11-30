"""Database-backed persona memory; agents depend on the portable protocol only."""

from collections.abc import Mapping, Sequence

from app.agents.middleware import LLMPipeline
from app.domain.memory import CoreMemory, FusedHit, Memory, MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.memory.beliefs import BeliefChange
from app.memory.contradiction import Classifier
from app.memory.rerank import Reranker
from app.memory.retrieval import (
    CompositeRetriever,
    Embedder,
    HybridRetriever,
    RerankingRetriever,
    RetrievalRequest,
    Retrieved,
    Retriever,
)
from app.memory.scoring import ProvenanceAffinity, RetrievalWeights
from app.services.memory import MemoryService


class ScopedPersonaMemory:
    def __init__(
        self,
        db: Database,
        pipeline: LLMPipeline,
        embedder: Embedder | None,
        scope: MemoryScope,
        *,
        reranker: Reranker | None = None,
        classifier: Classifier | None = None,
    ) -> None:
        self._db = db
        self._scope = scope
        self._embedder = embedder
        self._reranker = reranker
        self._classifier = classifier
        self._service = MemoryService(db, pipeline, embedder=embedder)

    @property
    def scope(self) -> MemoryScope:
        return self._scope

    async def hybrid(
        self,
        embedding: Sequence[float],
        keywords: str,
        *,
        as_of_round: int,
        limit: int = 30,
        candidates: int = 30,
        rrf_k: int = 60,
    ) -> list[FusedHit]:
        # Embed/rerank outside transactions; keep only the SQL query scoped here.
        async with self._db.session() as session:
            return await MemoryRepository(session, self.scope).hybrid(
                embedding,
                keywords,
                as_of_round=as_of_round,
                limit=limit,
                candidates=candidates,
                rrf_k=rrf_k,
            )

    async def recall(
        self,
        request: RetrievalRequest,
        *,
        weights: RetrievalWeights,
        trust: Mapping[str, float],
    ) -> list[Retrieved]:
        if self._embedder is None:
            # Explicit degraded retrieval, without inventing dense vectors.
            async with self._db.session() as session:
                memories = await MemoryRepository(session, self.scope).as_of(
                    request.as_of_round, limit=request.limit
                )
            return [
                Retrieved(memory=m, score=1 / (i + 1), components={"degraded_recency": 1 / (i + 1)})
                for i, m in enumerate(memories)
            ]
        candidates: Retriever = HybridRetriever(self, self._embedder)
        if self._reranker is not None:
            candidates = RerankingRetriever(candidates, self._reranker)
        return await CompositeRetriever(
            candidates,
            self._embedder,
            viewer=self.scope.agent_id,
            weights=weights,
            affinity=ProvenanceAffinity(trust),
        ).retrieve(request)

    async def core(self) -> CoreMemory:
        return await self._service.read_core_memory(
            run_id=self.scope.run_id,
            agent_id=self.scope.agent_id,
        )

    async def revise(
        self,
        evidence: Sequence[Memory],
        *,
        round_number: int,
        skepticism: float,
        trust: Mapping[str, float],
    ) -> list[BeliefChange]:
        # Beliefs store their latest revision, not historical versions. Replaying
        # an earlier turn must not revise today's confidence using yesterday's data.
        async with self._db.session() as session:
            beliefs = await MemoryRepository(session, self.scope).beliefs()
        if any(belief.updated_round > round_number for belief in beliefs):
            raise ValueError("belief state is newer than the requested persona turn")
        return await self._service.revise_beliefs(
            run_id=self.scope.run_id,
            agent_id=self.scope.agent_id,
            round_number=round_number,
            evidence=evidence,
            skepticism=skepticism,
            trust={**trust, self.scope.agent_id: 1.0},
            classifier=self._classifier,
        )
