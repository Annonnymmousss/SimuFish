"""Agent inspectors: profile and memory state, paged memories, retrieval preview."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import EmbedderDep, RerankerDep, RunServiceDep
from app.domain.inspection import AgentInspection, MemoryPage, RetrievalPreview
from app.memory.scoring import RetrievalWeights
from app.services.inspection import AgentInspectionService

router = APIRouter(prefix="/runs/{run_id}/agents/{agent_id}", tags=["agents"])

MemoryKindFilter = Literal["observation", "reflection", "belief", "semantic", "summary"]


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=2000)
    as_of_round: int = Field(ge=0)
    weights: RetrievalWeights = Field(default_factory=RetrievalWeights)
    limit: int = Field(default=8, ge=1, le=20)


@router.get("", response_model=AgentInspection)
async def inspect_agent(
    run_id: UUID, agent_id: str, runs: RunServiceDep, embedder: EmbedderDep
) -> AgentInspection:
    # The embedder decides which retrieval mode the inspector reports.
    return await AgentInspectionService(runs, embedder).agent(run_id, agent_id)


@router.get("/memories", response_model=MemoryPage)
async def list_memories(
    run_id: UUID,
    agent_id: str,
    runs: RunServiceDep,
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=25, ge=1, le=100),
    kind: MemoryKindFilter | None = None,
) -> MemoryPage:
    return await AgentInspectionService(runs).memories(
        run_id, agent_id, offset=offset, limit=limit, kind=kind
    )


@router.post("/retrieval-preview", response_model=RetrievalPreview)
async def preview_retrieval(
    run_id: UUID,
    agent_id: str,
    body: PreviewRequest,
    runs: RunServiceDep,
    embedder: EmbedderDep,
    reranker: RerankerDep,
) -> RetrievalPreview:
    """Re-run this agent's retrieval with chosen weights. Read-only: no access is
    recorded and nothing decays, so previews never change the run."""
    return await AgentInspectionService(runs, embedder, reranker).preview(
        run_id,
        agent_id,
        query=body.query,
        as_of_round=body.as_of_round,
        weights=body.weights,
        limit=body.limit,
    )
