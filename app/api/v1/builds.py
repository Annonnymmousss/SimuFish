"""World-build endpoints: start a build, inspect where it stopped, review it.

Three verbs over a suspended graph. `GET` is not a convenience — it is how a
reviewer finds out what they are being asked, possibly days after the build ran
and from a process that never saw it start, because the answer comes out of the
checkpoint rather than out of memory.

The world itself is not a resource yet: `World` rows, versioning and
`POST /worlds/{id}/approve` arrive with Phase 4.5. Until then the build's own
thread is the record, which is why the draft is read back from
`GET /builds/{id}` rather than from a table.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import ScenarioServiceDep, WorldBuildServiceDep
from app.domain.review import (
    BuildStatus,
    PendingReview,
    ReviewDecision,
    ReviewEdits,
    ReviewEntry,
)
from app.domain.world import Entity, Relationship, WorldRule
from app.services.world_build import BuildSnapshot

router = APIRouter(tags=["builds"])


class ReviewRequest(BaseModel):
    """A reviewer's answer to the approval interrupt.

    `edits` carries *fields*, keyed by the keys `pending_review` listed — never
    whole objects. A reviewer who could post a replacement list would silently
    drop the evidence spans and folded aliases their screen never showed.
    """

    model_config = ConfigDict(extra="forbid")

    decision: ReviewDecision = Field(examples=["approve"])
    by: str = Field(min_length=1, max_length=120, examples=["jatin"])
    note: str = Field(default="", max_length=500)
    edits: ReviewEdits = Field(default_factory=ReviewEdits)


class BuildResponse(BaseModel):
    build_id: UUID
    status: BuildStatus
    #: Nodes the graph will run next. Empty once it has finished.
    next: list[str]
    entities: list[Entity]
    relationships: list[Relationship]
    rules: list[WorldRule]
    #: Entity names resolution folded together, so a review screen can show what
    #: was merged and a reviewer can undo it.
    merged: dict[str, list[str]]
    #: What the scenario left too unclear to build on, when the build stopped to ask.
    unclear: list[str]
    #: Present while the graph is suspended: the question, and the keys to answer it with.
    pending_review: PendingReview | None
    #: Why the last review round was refused. Empty when the last one was applied.
    rejected: list[str]
    #: Every human decision on this build, oldest first.
    provenance: list[ReviewEntry]
    #: The checkpoint this answer was read from — the handle Phase 3.5 forks on.
    checkpoint_id: str | None

    @classmethod
    def of(cls, snapshot: BuildSnapshot) -> BuildResponse:
        values: dict[str, Any] = snapshot.values
        return cls(
            build_id=snapshot.build_id,
            status=snapshot.status,
            next=list(snapshot.next_nodes),
            entities=[Entity.model_validate(item) for item in values.get("entities") or []],
            relationships=[
                Relationship.model_validate(item) for item in values.get("relationships") or []
            ],
            rules=[WorldRule.model_validate(item) for item in values.get("rules") or []],
            merged=values.get("merged") or {},
            unclear=values.get("unclear") or [],
            pending_review=snapshot.pending,
            rejected=values.get("rejected") or [],
            provenance=[
                ReviewEntry.model_validate(entry) for entry in values.get("provenance") or []
            ],
            checkpoint_id=snapshot.checkpoint_id,
        )


@router.post(
    "/scenarios/{scenario_id}/build",
    response_model=BuildResponse,
    status_code=status.HTTP_201_CREATED,
)
async def build_world(
    scenario_id: UUID, scenarios: ScenarioServiceDep, builds: WorldBuildServiceDep
) -> BuildResponse:
    """Extract a draft world from a scenario, then stop for review.

    Returns 201 with the draft and the review request: the build is created and
    waiting, not finished. A world is never used unreviewed (PRD 4.5).
    """
    scenario = await scenarios.get(scenario_id)
    snapshot = await builds.start(
        scenario=scenario.prompt, documents="\n\n".join(scenario.seed_docs)
    )
    return BuildResponse.of(snapshot)


@router.get("/builds/{build_id}", response_model=BuildResponse)
async def get_build(build_id: UUID, builds: WorldBuildServiceDep) -> BuildResponse:
    """The draft, the decisions taken on it, and what is being asked now."""
    return BuildResponse.of(await builds.get(build_id))


@router.post("/builds/{build_id}/review", response_model=BuildResponse)
async def review_build(
    build_id: UUID, body: ReviewRequest, builds: WorldBuildServiceDep
) -> BuildResponse:
    """Resume a suspended build with an approval or a set of edits.

    A revision is applied and the build comes straight back for another look, so
    the reviewer judges what their edits produced. Reviewing a build that is not
    waiting is a 409: approving twice must not look like it worked.
    """
    snapshot = await builds.review(
        build_id, decision=body.decision, by=body.by, note=body.note, edits=body.edits
    )
    return BuildResponse.of(snapshot)
