"""World use-cases: approving a build into a world, and revising one into the next version.

**Approval is the moment a world comes into existence.** Before it, the draft lives
in its build's checkpoint, where review can still change it; after it, the world is
a stored, numbered, immutable artifact. That boundary is why only approved worlds
are in the table at all: "a world is never used unreviewed" (PRD 4.5) stops being a
rule anyone has to enforce and becomes a property of where the rows come from.

**Editing never mutates.** A `PATCH` applies the edits to the current version and
inserts the next one, so a run that cited version 1 still means what it meant. The
roadmap asks for immutability "once a run references them"; doing it unconditionally
is both stronger and cheaper, because it needs no knowledge of which runs exist.

This service composes the build service rather than duplicating it. Approval has to
resume the Phase-3 interrupt, and there is exactly one place that knows how — two
doors into one room is how two paths end up disagreeing about what approval means.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

from app.core.errors import ConflictError, DomainValidationError, NotFoundError
from app.core.logging import get_logger
from app.domain.review import ReviewDecision, ReviewEdits, apply_review
from app.domain.world import (
    AgentProfile,
    Entity,
    Relationship,
    World,
    WorldRule,
)
from app.infra.repositories.worlds import WorldRepository
from app.services.world_build import BuildSnapshot, WorldBuildService

_log = get_logger("app.services.worlds")


@dataclass(frozen=True, slots=True)
class ReviewOutcome:
    """What a review did: where the build is now, and the world if one was created."""

    snapshot: BuildSnapshot
    world: World | None


class WorldService:
    def __init__(self, repo: WorldRepository, builds: WorldBuildService) -> None:
        self._repo = repo
        self._builds = builds

    async def review(
        self,
        build_id: UUID,
        *,
        decision: ReviewDecision,
        by: str,
        note: str = "",
        edits: ReviewEdits | None = None,
    ) -> ReviewOutcome:
        """Resume a suspended build, and store the world if the answer was yes.

        One door. The build service owns resuming the interrupt and this owns what
        an approval *means* — that a world now exists — so a caller never has to
        know which of the two to talk to.
        """
        snapshot = await self._builds.review(
            build_id, decision=decision, by=by, note=note, edits=edits
        )
        if snapshot.status != "approved":
            return ReviewOutcome(snapshot=snapshot, world=None)
        return ReviewOutcome(snapshot=snapshot, world=await self._persist(snapshot, by=by))

    async def get(self, world_id: UUID) -> World:
        world = await self._repo.get(world_id)
        if world is None:
            raise NotFoundError(
                f"World {world_id} does not exist.", details={"world_id": str(world_id)}
            )
        return world

    async def versions(self, scenario_id: UUID) -> list[World]:
        """Every version of this scenario's world, newest first."""
        return await self._repo.versions(scenario_id)

    async def revise(self, world_id: UUID, *, by: str, edits: ReviewEdits) -> World:
        """Apply edits to a world and store the result as the next version.

        The merge is the same one the review interrupt uses: fields, keyed by name,
        applied atomically or not at all. Reusing it means an edit made here cannot
        behave differently from the same edit made during review — and the world's
        own invariants get the last word, so an edit that would leave a dangling
        relationship is refused rather than stored.
        """
        current = await self.get(world_id)
        if edits.is_empty:
            raise DomainValidationError("A revision must change something.")

        outcome = apply_review(
            entities=[entity.model_dump() for entity in current.entities],
            relationships=[edge.model_dump() for edge in current.relationships],
            rules=[rule.model_dump() for rule in current.rules],
            edits=edits,
            profiles=[p.model_dump() for p in current.agent_profiles],
        )
        if not outcome.applied:
            raise DomainValidationError(
                "The revision was refused.", details={"reasons": outcome.rejections}
            )

        version = await self._repo.next_version(current.scenario_id)
        revised = _world(
            scenario_id=current.scenario_id,
            version=version,
            entities=outcome.entities,
            relationships=outcome.relationships,
            rules=outcome.rules,
            profiles=tuple(AgentProfile.model_validate(p) for p in outcome.profiles),
        )
        build_id = await self._repo.build_of(world_id)
        assert build_id is not None, "a stored world always has the build it came from"
        stored = await self._repo.add(revised, build_id=build_id, approved_by=by)
        await self._repo.session.commit()
        _log.info(
            "world.revised",
            world_id=str(stored.id),
            from_world=str(world_id),
            version=stored.version,
            by=by,
            changes=len(outcome.changes),
        )
        return stored

    async def _persist(self, snapshot: BuildSnapshot, *, by: str) -> World:
        scenario_id = snapshot.values.get("scenario_id")
        if not scenario_id:
            # Only reachable for a build started before builds carried their
            # scenario, which is to say a checkpoint older than this subphase.
            raise ConflictError(
                f"Build {snapshot.build_id} does not record which scenario it was built from.",
                details={"build_id": str(snapshot.build_id)},
            )

        version = await self._repo.next_version(UUID(str(scenario_id)))
        world = _world(
            scenario_id=UUID(str(scenario_id)),
            version=version,
            entities=[entity.model_dump() for entity in snapshot.entities],
            relationships=[edge.model_dump() for edge in snapshot.relationships],
            rules=snapshot.values.get("rules") or [],
            profiles=tuple(
                AgentProfile.model_validate(p) for p in snapshot.values.get("agent_profiles") or []
            ),
        )
        stored = await self._repo.add(world, build_id=snapshot.build_id, approved_by=by)
        await self._repo.session.commit()
        _log.info(
            "world.approved",
            world_id=str(stored.id),
            scenario_id=str(scenario_id),
            build_id=str(snapshot.build_id),
            version=stored.version,
            by=by,
            entities=len(stored.entities),
        )
        return stored


def _world(
    *,
    scenario_id: UUID,
    version: int,
    entities: list[dict[str, object]],
    relationships: list[dict[str, object]],
    rules: list[dict[str, object]],
    profiles: tuple[AgentProfile, ...],
) -> World:
    """Build the domain object, letting its invariants refuse what they refuse.

    Validated here rather than at the repository, because a world that fails its
    own invariants should never reach a transaction in the first place.
    """
    try:
        return World(
            id=uuid4(),
            scenario_id=scenario_id,
            version=version,
            entities=tuple(Entity.model_validate(item) for item in entities),
            relationships=tuple(Relationship.model_validate(item) for item in relationships),
            rules=tuple(WorldRule.model_validate(item) for item in rules),
            agent_profiles=profiles,
            approved_by_human=True,
        )
    except ValueError as exc:
        raise DomainValidationError(
            "The world violates an invariant.", details={"violation": str(exc)}
        ) from exc
