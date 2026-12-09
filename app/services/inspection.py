"""Read-only agent inspection: profile, memory state, and retrieval previews.

Nothing here writes. Browsing memories records no access and a preview neither
records access nor decays anything, so inspecting a run cannot change what its
agents would retrieve next.
"""

from __future__ import annotations

from uuid import UUID

from app.agents.personas import Mechanisms, RouterPolicy
from app.core.errors import DomainValidationError, NotFoundError
from app.domain.inspection import (
    AgentInspection,
    MemoryPage,
    PreviewHit,
    RetrievalMode,
    RetrievalPreview,
)
from app.domain.memory import MemoryScope
from app.domain.world import AgentProfile
from app.infra.repositories.memories import MemoryRepository
from app.memory.rerank import Reranker
from app.memory.retrieval import Embedder, RetrievalRequest
from app.memory.scoring import RetrievalWeights
from app.services.personas import ScopedPersonaMemory
from app.services.runs import RunService


class AgentInspectionService:
    def __init__(
        self,
        runs: RunService,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
    ) -> None:
        self.runs = runs
        self.embedder = embedder
        self.reranker = reranker

    @property
    def retrieval(self) -> RetrievalMode:
        return "hybrid" if self.embedder is not None else "degraded_recency"

    async def _agent(self, run_id: UUID, agent_id: str) -> tuple[AgentProfile, int]:
        report = await self.runs.report(run_id)
        profile = next((p for p in report.run.world.agent_profiles if p.agent_id == agent_id), None)
        if profile is None:
            raise NotFoundError("Agent not found in this run.")
        return profile, report.final_state.round_number

    async def weights(self, run_id: UUID, profile: AgentProfile) -> RetrievalWeights:
        """The weights this agent deliberates with, after the run's persona controls."""
        options = await self.runs.options(run_id)
        base = getattr(self.runs.deliberation, "policy", None)
        policy = base if isinstance(base, RouterPolicy) else RouterPolicy()
        if options.persona_controls is not None:
            policy = policy.model_copy(update={"controls": options.persona_controls})
        return Mechanisms.from_profile(profile, policy).weights

    async def agent(self, run_id: UUID, agent_id: str) -> AgentInspection:
        profile, final_round = await self._agent(run_id, agent_id)
        weights = await self.weights(run_id, profile)
        scope = MemoryScope(run_id=run_id, agent_id=agent_id)
        async with self.runs.db.session() as session:
            repository = MemoryRepository(session, scope)
            core = await repository.core_memory()
            beliefs = await repository.beliefs()
            count = await repository.count()
        return AgentInspection(
            profile=profile,
            core=core,
            beliefs=tuple(beliefs),
            memory_count=count,
            final_round=final_round,
            weights=weights.model_dump(),
            retrieval=self.retrieval,
        )

    async def memories(
        self, run_id: UUID, agent_id: str, *, offset: int, limit: int, kind: str | None
    ) -> MemoryPage:
        await self._agent(run_id, agent_id)
        scope = MemoryScope(run_id=run_id, agent_id=agent_id)
        async with self.runs.db.session() as session:
            items, total = await MemoryRepository(session, scope).page(
                offset=offset, limit=limit, kind=kind
            )
        return MemoryPage(items=tuple(items), total=total, offset=offset, limit=limit)

    async def preview(
        self,
        run_id: UUID,
        agent_id: str,
        *,
        query: str,
        as_of_round: int,
        weights: RetrievalWeights,
        limit: int,
    ) -> RetrievalPreview:
        profile, final_round = await self._agent(run_id, agent_id)
        if not 0 <= as_of_round <= final_round:
            raise DomainValidationError("Round is outside the observed run horizon.")
        scope = MemoryScope(run_id=run_id, agent_id=agent_id)
        # The agents' own retrieval path, so the preview shows what they would
        # get rather than an approximation of it.
        recalled = await ScopedPersonaMemory(
            self.runs.db, self.runs.pipeline, self.embedder, scope, reranker=self.reranker
        ).recall(
            RetrievalRequest(query=query, as_of_round=as_of_round, limit=limit),
            weights=weights,
            trust=profile.trust,
        )
        return RetrievalPreview(
            as_of_round=as_of_round,
            retrieval=self.retrieval,
            hits=tuple(
                PreviewHit(memory=item.memory, score=item.score, components=dict(item.components))
                for item in recalled
            ),
        )
