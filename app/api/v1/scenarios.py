"""Scenario endpoints — the reference vertical slice (router -> service -> repo)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import ScenarioServiceDep
from app.domain.scenario import (
    MAX_PROMPT_CHARS,
    MAX_SEED_DOCS,
    MIN_PROMPT_CHARS,
    Scenario,
)

router = APIRouter(prefix="/scenarios", tags=["scenarios"])


class ScenarioCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200, examples=["AI HR-tech entrant, India"])
    prompt: str = Field(
        min_length=MIN_PROMPT_CHARS,
        max_length=MAX_PROMPT_CHARS,
        examples=["A new AI HR-tech startup enters the Indian SMB market at 999 INR per seat."],
    )
    seed_docs: list[str] = Field(default_factory=list, max_length=MAX_SEED_DOCS)


class ScenarioUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    prompt: str | None = Field(
        default=None, min_length=MIN_PROMPT_CHARS, max_length=MAX_PROMPT_CHARS
    )
    seed_docs: list[str] | None = Field(default=None, max_length=MAX_SEED_DOCS)


class ScenarioResponse(BaseModel):
    id: UUID
    title: str
    prompt: str
    seed_docs: list[str]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, scenario: Scenario) -> ScenarioResponse:
        return cls(
            id=scenario.id,
            title=scenario.title,
            prompt=scenario.prompt,
            seed_docs=list(scenario.seed_docs),
            created_at=scenario.created_at,
            updated_at=scenario.updated_at,
        )


class ScenarioListResponse(BaseModel):
    items: list[ScenarioResponse]
    total: int
    limit: int
    offset: int


@router.post("", response_model=ScenarioResponse, status_code=status.HTTP_201_CREATED)
async def create_scenario(
    body: ScenarioCreateRequest, service: ScenarioServiceDep
) -> ScenarioResponse:
    """Create a scenario from a prompt and up to five seed documents."""
    scenario = await service.create(title=body.title, prompt=body.prompt, seed_docs=body.seed_docs)
    return ScenarioResponse.of(scenario)


@router.get("", response_model=ScenarioListResponse)
async def list_scenarios(
    service: ScenarioServiceDep,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> ScenarioListResponse:
    """Newest scenarios first."""
    scenarios, total = await service.list_page(limit=limit, offset=offset)
    return ScenarioListResponse(
        items=[ScenarioResponse.of(s) for s in scenarios],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{scenario_id}", response_model=ScenarioResponse)
async def get_scenario(scenario_id: UUID, service: ScenarioServiceDep) -> ScenarioResponse:
    return ScenarioResponse.of(await service.get(scenario_id))


@router.patch("/{scenario_id}", response_model=ScenarioResponse)
async def update_scenario(
    scenario_id: UUID, body: ScenarioUpdateRequest, service: ScenarioServiceDep
) -> ScenarioResponse:
    scenario = await service.update(
        scenario_id, title=body.title, prompt=body.prompt, seed_docs=body.seed_docs
    )
    return ScenarioResponse.of(scenario)


@router.delete("/{scenario_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_scenario(scenario_id: UUID, service: ScenarioServiceDep) -> None:
    await service.delete(scenario_id)
