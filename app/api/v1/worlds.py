"""World endpoints: read a version, list a scenario's versions, revise into the next one.

There is no `POST /worlds/{id}/approve`. Approval resumes the Phase-3 interrupt and
`POST /builds/{id}/review` is where that lives; adding a second path to the same
transition would be two doors into one room, and the day they disagree about what
approval means is the day nobody can tell which one is right. What approval *does*
gained a step instead: it now stores the world, and the build response carries the
id of the world it created.

`PATCH` never changes a world. It applies the edits to the version named and
inserts the next one, so a result that cited version 1 still means what it meant.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import WorldServiceDep
from app.domain.review import ReviewEdits
from app.domain.world import AgentProfile, Entity, Relationship, World, WorldRule

router = APIRouter(prefix="/worlds", tags=["worlds"])


class WorldResponse(BaseModel):
    id: UUID
    scenario_id: UUID
    version: int
    entities: list[Entity]
    relationships: list[Relationship]
    rules: list[WorldRule]
    agent_profiles: list[AgentProfile]
    #: Always true for a stored world: only approved worlds are stored at all.
    approved_by_human: bool

    @classmethod
    def of(cls, world: World) -> WorldResponse:
        return cls(
            id=world.id,
            scenario_id=world.scenario_id,
            version=world.version,
            entities=list(world.entities),
            relationships=list(world.relationships),
            rules=list(world.rules),
            agent_profiles=list(world.agent_profiles),
            approved_by_human=world.approved_by_human,
        )


class WorldSummary(BaseModel):
    """One version in a scenario's history, without its contents."""

    id: UUID
    version: int
    entities: int
    relationships: int
    rules: int


class WorldVersionsResponse(BaseModel):
    scenario_id: UUID
    #: Newest first. Every one of these is immutable and still citable.
    items: list[WorldSummary]


class ReviseRequest(BaseModel):
    """Field edits, keyed as the world lists its entities, relationships and rules.

    The same shape a review round takes, and merged by the same code, so an edit
    made here cannot behave differently from the same edit made during review.
    """

    model_config = ConfigDict(extra="forbid")

    by: str = Field(min_length=1, max_length=120, examples=["jatin"])
    edits: ReviewEdits


@router.get("/{world_id}", response_model=WorldResponse)
async def get_world(world_id: UUID, worlds: WorldServiceDep) -> WorldResponse:
    """One version of a world, exactly as it was approved."""
    return WorldResponse.of(await worlds.get(world_id))


@router.patch("/{world_id}", response_model=WorldResponse, status_code=status.HTTP_201_CREATED)
async def revise_world(
    world_id: UUID, body: ReviseRequest, worlds: WorldServiceDep
) -> WorldResponse:
    """Apply edits and store the result as the **next** version.

    201, not 200: the response is a new resource at a new id. The version named in
    the path is untouched and still readable, which is the whole point — a run that
    cited it has not had the ground moved under it.
    """
    return WorldResponse.of(await worlds.revise(world_id, by=body.by, edits=body.edits))


@router.get("", response_model=WorldVersionsResponse)
async def list_versions(scenario_id: UUID, worlds: WorldServiceDep) -> WorldVersionsResponse:
    """Every version of one scenario's world, newest first."""
    versions = await worlds.versions(scenario_id)
    return WorldVersionsResponse(
        scenario_id=scenario_id,
        items=[
            WorldSummary(
                id=world.id,
                version=world.version,
                entities=len(world.entities),
                relationships=len(world.relationships),
                rules=len(world.rules),
            )
            for world in versions
        ],
    )
