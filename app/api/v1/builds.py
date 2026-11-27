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

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.agents.graph.timetravel import CheckpointRef
from app.api.deps import ScenarioServiceDep, WorldBuildServiceDep, WorldServiceDep
from app.core.errors import NotFoundError
from app.domain.population import DiversityReport, PopulationConfig, diversity
from app.domain.review import (
    BuildStatus,
    PendingReview,
    ReviewDecision,
    ReviewEdits,
    ReviewEntry,
)
from app.domain.scenario import MAX_PROMPT_CHARS, MAX_SEED_DOCS, MIN_PROMPT_CHARS
from app.domain.world import AgentProfile, Entity, MergeRecord, Relationship, WorldRule
from app.memory.graph import GraphReport, Neighbour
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


class ForkRequest(BaseModel):
    """Where to fork from, and what to change on the way.

    The overrides are the inputs a build is a function of. Changing one and
    forking at the checkpoint before it reads it is the smallest possible A/B:
    everything upstream is shared, so the difference between the two builds is
    the difference between the inputs and nothing else (PRD 11.1).
    """

    model_config = ConfigDict(extra="forbid")

    checkpoint_id: str = Field(min_length=1, max_length=64)
    scenario: str | None = Field(
        default=None, min_length=MIN_PROMPT_CHARS, max_length=MAX_PROMPT_CHARS
    )
    documents: list[str] | None = Field(default=None, max_length=MAX_SEED_DOCS)


class ForkOrigin(BaseModel):
    """Where a forked build came from. Absent on a build that was started fresh."""

    build_id: UUID
    checkpoint_id: str
    #: Position in the source build's history, which is the part a human reads.
    step: int
    at: str


class CheckpointResponse(BaseModel):
    """One point in a build's history: the state a node was about to see."""

    checkpoint_id: str
    step: int
    #: What would run next from here. Empty where the build had finished.
    next: list[str]
    created_at: str
    #: LangGraph's own label: `input`, `loop`, `update` or `fork`.
    source: str

    @classmethod
    def of(cls, ref: CheckpointRef) -> CheckpointResponse:
        return cls(
            checkpoint_id=ref.id,
            step=ref.step,
            next=list(ref.next_nodes),
            created_at=ref.created_at,
            source=ref.source,
        )


class CheckpointListResponse(BaseModel):
    build_id: UUID
    #: Newest first, as LangGraph orders a thread's history.
    items: list[CheckpointResponse]


class BuildResponse(BaseModel):
    build_id: UUID
    status: BuildStatus
    #: Nodes the graph will run next. Empty once it has finished.
    next: list[str]
    agent_profiles: list[AgentProfile]
    diversity: DiversityReport | None
    population_config: PopulationConfig | None
    entities: list[Entity]
    relationships: list[Relationship]
    rules: list[WorldRule]
    #: Every resolution decision, with the folded entities kept whole. A reviewer
    #: who suspects two real competitors were merged needs the body of what was
    #: folded, not a list of names — and needs it to be able to put one back.
    merges: list[MergeRecord]
    #: What the scenario left too unclear to build on, when the build stopped to ask.
    unclear: list[str]
    #: Present while the graph is suspended: the question, and the keys to answer it with.
    pending_review: PendingReview | None
    #: Why the last review round was refused. Empty when the last one was applied.
    rejected: list[str]
    #: Items extraction produced and the pipeline dropped, because their quoted
    #: evidence was not in the source. Surfaced rather than only logged: "named,
    #: not silently discarded" is not true of something a caller cannot see.
    uncited: list[str]
    #: Every human decision on this build, oldest first.
    provenance: list[ReviewEntry]
    #: The checkpoint this answer was read from — the handle a fork is taken at.
    checkpoint_id: str | None
    #: Set when this build was forked from another one.
    forked_from: ForkOrigin | None
    #: The world this build's approval created. Null until it is approved: before
    #: that the draft lives in the checkpoint, which is the one place it can still
    #: be edited.
    world_id: UUID | None
    #: What the draft looks like as a graph, and what looks wrong with it. Derived
    #: on read, so it cannot disagree with the entities above.
    graph: GraphReport

    @classmethod
    def of(
        cls,
        snapshot: BuildSnapshot,
        report: GraphReport,
        world_id: UUID | None = None,
    ) -> BuildResponse:
        values: dict[str, Any] = snapshot.values
        return cls(
            build_id=snapshot.build_id,
            status=snapshot.status,
            next=list(snapshot.next_nodes),
            population_config=(
                PopulationConfig.model_validate(values["population_config"])
                if values.get("population_config")
                else None
            ),
            agent_profiles=[
                AgentProfile.model_validate(p) for p in values.get("agent_profiles") or []
            ],
            diversity=(
                diversity([AgentProfile.model_validate(p) for p in values["agent_profiles"]])
                if values.get("agent_profiles")
                else None
            ),
            entities=[Entity.model_validate(item) for item in values.get("entities") or []],
            relationships=[
                Relationship.model_validate(item) for item in values.get("relationships") or []
            ],
            rules=[WorldRule.model_validate(item) for item in values.get("rules") or []],
            merges=[MergeRecord.model_validate(item) for item in values.get("merges") or []],
            unclear=values.get("unclear") or [],
            pending_review=snapshot.pending,
            rejected=values.get("rejected") or [],
            uncited=values.get("uncited") or [],
            provenance=[
                ReviewEntry.model_validate(entry) for entry in values.get("provenance") or []
            ],
            checkpoint_id=snapshot.checkpoint_id,
            forked_from=(
                ForkOrigin.model_validate(snapshot.forked_from) if snapshot.forked_from else None
            ),
            graph=report,
            world_id=world_id,
        )


@router.post(
    "/scenarios/{scenario_id}/build",
    response_model=BuildResponse,
    status_code=status.HTTP_201_CREATED,
)
async def build_world(
    scenario_id: UUID,
    scenarios: ScenarioServiceDep,
    builds: WorldBuildServiceDep,
    population: PopulationConfig | None = None,
) -> BuildResponse:
    """Extract a draft world from a scenario, then stop for review.

    Returns 201 with the draft and the review request: the build is created and
    waiting, not finished. A world is never used unreviewed (PRD 4.5).
    """
    scenario = await scenarios.get(scenario_id)
    # Passed as separate documents, not joined: a citation has to be able to say
    # which document a span came from.
    snapshot = await builds.start(
        scenario=scenario.prompt,
        documents=scenario.seed_docs,
        scenario_id=scenario.id,
        population=population,
    )
    return BuildResponse.of(snapshot, builds.report_of(snapshot))


@router.get("/builds/{build_id}", response_model=BuildResponse)
async def get_build(build_id: UUID, builds: WorldBuildServiceDep) -> BuildResponse:
    """The draft, the decisions taken on it, and what is being asked now."""
    snapshot = await builds.get(build_id)
    return BuildResponse.of(snapshot, builds.report_of(snapshot))


@router.get("/builds/{build_id}/checkpoints", response_model=CheckpointListResponse)
async def list_checkpoints(
    build_id: UUID, builds: WorldBuildServiceDep, limit: int = Query(default=50, ge=1, le=500)
) -> CheckpointListResponse:
    """Every point this build could be forked from, newest first.

    One per node, because that is how often the graph checkpoints. `next` names
    what the checkpoint was about to run, which is what a fork there would re-run.
    """
    return CheckpointListResponse(
        build_id=build_id,
        items=[
            CheckpointResponse.of(ref) for ref in await builds.checkpoints(build_id, limit=limit)
        ],
    )


@router.post(
    "/builds/{build_id}/fork", response_model=BuildResponse, status_code=status.HTTP_201_CREATED
)
async def fork_build(
    build_id: UUID, body: ForkRequest, builds: WorldBuildServiceDep
) -> BuildResponse:
    """Start a second build from a point in this one's history and run it.

    The new build has its own id and its own history from that point on; the
    original is untouched, including by anything the fork goes on to do. What is
    *shared* is everything before the fork point, which is the saving: the two
    builds differ by the work after the checkpoint, not by a whole pipeline.
    """
    snapshot = await builds.fork_build(
        build_id,
        checkpoint_id=body.checkpoint_id,
        scenario=body.scenario,
        documents=body.documents,
    )
    return BuildResponse.of(snapshot, builds.report_of(snapshot))


class NeighbourResponse(BaseModel):
    """An entity one edge away, and the edge that reaches it."""

    name: str
    type: str
    strength: float
    direction: str


class EntityGraphResponse(BaseModel):
    """One entity's place in the world, as the rest of the system will ask for it."""

    entity: str
    neighbours: list[NeighbourResponse]
    #: Everything within `hops` edges. The graph half of Phase 6's retrieval score.
    reach: list[str]
    #: Clusters this entity belongs to, as the whole partition of the world.
    communities: list[list[str]]


@router.get("/builds/{build_id}/graph/{entity}", response_model=EntityGraphResponse)
async def get_entity_graph(
    build_id: UUID,
    entity: str,
    builds: WorldBuildServiceDep,
    hops: int = Query(default=2, ge=1, le=5),
) -> EntityGraphResponse:
    """Who an entity is connected to, and how far its influence travels.

    The queries later phases need, exposed now because a reviewer looking at a
    `disconnected_world` finding wants exactly this: what *is* this thing joined
    to, and what did the extraction think it reaches.
    """
    snapshot = await builds.get(build_id)
    graph = builds.graph_of(snapshot)
    if entity not in graph.names:
        raise NotFoundError(
            f"Build {build_id} has no entity {entity!r}.",
            details={"build_id": str(build_id), "entity": entity},
        )
    return EntityGraphResponse(
        entity=entity,
        neighbours=[_neighbour(item) for item in graph.neighbours(entity)],
        reach=sorted(graph.reach(entity, hops)),
        communities=[sorted(group) for group in graph.communities()],
    )


def _neighbour(item: Neighbour) -> NeighbourResponse:
    return NeighbourResponse(
        name=item.name, type=item.type, strength=item.strength, direction=item.direction
    )


@router.post("/builds/{build_id}/review", response_model=BuildResponse)
async def review_build(
    build_id: UUID, body: ReviewRequest, builds: WorldBuildServiceDep, worlds: WorldServiceDep
) -> BuildResponse:
    """Resume a suspended build with an approval or a set of edits.

    A revision is applied and the build comes straight back for another look, so
    the reviewer judges what their edits produced. Reviewing a build that is not
    waiting is a 409: approving twice must not look like it worked.

    An **approval also stores the world**, and the response carries its id. This is
    the only door to that transition: there is no `POST /worlds/{id}/approve`,
    because two paths into one state change eventually disagree about it.
    """
    outcome = await worlds.review(
        build_id, decision=body.decision, by=body.by, note=body.note, edits=body.edits
    )
    return BuildResponse.of(
        outcome.snapshot,
        builds.report_of(outcome.snapshot),
        world_id=outcome.world.id if outcome.world else None,
    )
