"""World-build use-cases: start a build, inspect where it stopped, resume it.

A build is a **durable object**, not a request. It runs several model calls, then
suspends on a human and may sit there for a day; the process that started it is
free to be restarted or redeployed in the meantime. So nothing about a build is
held in memory here — every call reads the build's state back from its
checkpoint, which makes this service a thin, stateless front for the graph.

`thread_id = build_id` is the whole addressing story, the same convention runs
use (`app/agents/graph/checkpointer.py`). A build gets its own id rather than
reusing the scenario's, so re-building a scenario after an edit starts a fresh
history instead of colliding with the one a reviewer already approved.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

from app.agents.graph.checkpointer import thread_config
from app.agents.graph.timetravel import CheckpointRef, fork, history
from app.agents.graph.world_build import build_world_graph, initial_build_state
from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.core.config import Settings
from app.core.errors import ConflictError, DomainValidationError, NotFoundError
from app.core.logging import get_logger
from app.domain.population import PopulationConfig, PopulationError
from app.domain.review import (
    BuildStatus,
    PendingReview,
    Review,
    ReviewDecision,
    ReviewEdits,
)
from app.domain.world import Entity, Relationship
from app.memory.embeddings import Embedder
from app.memory.graph import GraphReport, WorldGraph, WorldGraphCache

_log = get_logger("app.services.world_build")


@dataclass(frozen=True, slots=True)
class BuildSnapshot:
    """Where a build has got to, as of one checkpoint."""

    build_id: UUID
    status: BuildStatus
    values: dict[str, Any]
    #: What the reviewer is being asked, when the graph is suspended on them.
    pending: PendingReview | None
    #: Nodes the graph would run next. Empty once it has finished.
    next_nodes: tuple[str, ...]
    checkpoint_id: str | None

    @property
    def awaiting_approval(self) -> bool:
        return self.pending is not None

    @property
    def entities(self) -> list[Entity]:
        """The draft's entities, typed. Validated on read, as the graph nodes do."""
        return [Entity.model_validate(item) for item in self.values.get("entities") or []]

    @property
    def relationships(self) -> list[Relationship]:
        return [
            Relationship.model_validate(item) for item in self.values.get("relationships") or []
        ]

    @property
    def forked_from(self) -> dict[str, Any] | None:
        origin = self.values.get("forked_from")
        return dict(origin) if origin else None


class WorldBuildService:
    def __init__(
        self,
        pipeline: LLMPipeline,
        checkpointer: BaseCheckpointSaver[Any],
        *,
        settings: Settings,
        prompts: PromptRegistry | None = None,
        embedder: Embedder | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._graph = build_world_graph(
            pipeline,
            prompts=prompts,
            checkpointer=checkpointer,
            embedder=embedder,
            threshold=settings.entity_merge_threshold,
        )
        # Kept as well as handed to the graph: forking reads and writes
        # checkpoints directly, which is below the level the graph exposes.
        self._checkpointer = checkpointer
        self._durability = settings.graph_durability
        self._now = now or (lambda: datetime.now(UTC))
        # Keyed by content, so a draft that changes between review rounds gets a
        # new graph and one that does not gets the cached one.
        self._graphs = WorldGraphCache()

    async def start(
        self,
        *,
        scenario: str,
        documents: Sequence[str] = (),
        scenario_id: UUID | None = None,
        build_id: UUID | None = None,
        population: PopulationConfig | None = None,
    ) -> BuildSnapshot:
        """Run the pipeline until it finishes or suspends for review."""
        build_id = build_id or uuid4()
        try:
            await self._graph.ainvoke(
                initial_build_state(
                    scenario, documents, scenario_id=str(scenario_id or ""), population=population
                ),
                config=thread_config(build_id),
                durability=self._durability,
            )
        except PopulationError as exc:
            raise DomainValidationError(
                "The world population could not be generated.", details={"reason": str(exc)}
            ) from exc
        snapshot = await self.get(build_id)
        _log.info(
            "world.build_started",
            build_id=str(build_id),
            status=snapshot.status,
            entities=len(snapshot.values.get("entities") or []),
        )
        return snapshot

    async def get(self, build_id: UUID) -> BuildSnapshot:
        state = await self._graph.aget_state(thread_config(build_id))
        if not state.values:
            raise NotFoundError(
                f"Build {build_id} does not exist.", details={"build_id": str(build_id)}
            )
        pending = state.interrupts[0].value if state.interrupts else None
        return BuildSnapshot(
            build_id=build_id,
            # A graph suspended on a person is awaiting approval whatever the
            # state says: the pending interrupt is the fact, and `status` is the
            # record of decisions already taken. Deriving it here means the two
            # cannot disagree.
            status="awaiting_approval" if pending else state.values["status"],
            values=dict(state.values),
            pending=PendingReview.model_validate(pending) if pending else None,
            next_nodes=tuple(state.next),
            checkpoint_id=(state.config or {}).get("configurable", {}).get("checkpoint_id"),
        )

    def graph_of(self, snapshot: BuildSnapshot) -> WorldGraph:
        """The graph of a build's current draft, from the cache when unchanged.

        Derived on read rather than stored in state: a graph written into the
        build would be a second copy of the entities, free to disagree with the
        first. The cache makes that cheap without making it stale.
        """
        return self._graphs.get(snapshot.entities, snapshot.relationships)

    def report_of(self, snapshot: BuildSnapshot) -> GraphReport:
        """What a reviewer should be asked about this draft's shape."""
        return self.graph_of(snapshot).report()

    async def checkpoints(self, build_id: UUID, *, limit: int | None = None) -> list[CheckpointRef]:
        """A build's history, newest first.

        Asking for the build first, so an unknown id is a 404 rather than an
        empty list: "no history" and "no such build" are different answers.
        """
        await self.get(build_id)
        return await history(self._graph, build_id, limit=limit)

    async def fork_build(
        self,
        build_id: UUID,
        *,
        checkpoint_id: str,
        scenario: str | None = None,
        documents: Sequence[str] | None = None,
        into: UUID | None = None,
    ) -> BuildSnapshot:
        """Start a second build from a point in this one's history, then run it.

        What the fork re-runs is everything from that checkpoint onward and
        nothing before it: forking at rule derivation keeps the extraction the
        original paid for. That is the arithmetic the comparison engine needs —
        two variants for the cost of one plus the difference between them.

        The new build is resumed immediately, because a fork that sits at the
        point it was copied from has not told anyone anything yet.
        """
        await self.get(build_id)
        new_id = into or uuid4()
        # The history is read before the copy rather than after it, because the
        # step has to be *inside* the value being written — stamping it onto the
        # dict afterwards would change this process's copy and nothing else.
        source = next(
            (ref for ref in await self.checkpoints(build_id) if ref.id == checkpoint_id), None
        )
        if source is None:
            raise NotFoundError(
                f"Build {build_id} has no checkpoint {checkpoint_id}.",
                details={"build_id": str(build_id), "checkpoint_id": checkpoint_id},
            )
        origin = {
            "build_id": str(build_id),
            "checkpoint_id": checkpoint_id,
            "step": source.step,
            "at": self._now().isoformat(),
        }
        overrides: dict[str, Any] = {"forked_from": origin}
        if scenario is not None:
            overrides["scenario"] = scenario
        if documents is not None:
            overrides["documents"] = list(documents)

        point = await fork(
            self._checkpointer,
            source=build_id,
            checkpoint_id=checkpoint_id,
            into=new_id,
            overrides=overrides,
        )
        # Resume with no input: the copied checkpoint already says where to start.
        await self._graph.ainvoke(None, config=thread_config(new_id), durability=self._durability)
        snapshot = await self.get(new_id)
        _log.info(
            "world.build_forked",
            build_id=str(new_id),
            forked_from=str(build_id),
            step=point.step,
            overrode=sorted(set(overrides) - {"forked_from"}),
            status=snapshot.status,
        )
        return snapshot

    async def review(
        self,
        build_id: UUID,
        *,
        decision: ReviewDecision,
        by: str,
        note: str = "",
        edits: ReviewEdits | None = None,
    ) -> BuildSnapshot:
        """Resume a suspended build with a human decision.

        The timestamp is stamped **here**, outside the graph, and travels with the
        resume value into the checkpoint. A node that read a clock would record a
        different instant every time it was replayed, which is the one thing an
        audit entry must not do.
        """
        current = await self.get(build_id)
        if not current.awaiting_approval:
            raise ConflictError(
                f"Build {build_id} is not waiting for a review (status: {current.status}).",
                details={"build_id": str(build_id), "status": current.status},
            )

        review = Review(
            decision=decision,
            by=by,
            at=self._now().isoformat(),
            note=note,
            edits=edits or ReviewEdits(),
        )
        await self._graph.ainvoke(
            Command(resume=review.model_dump()),
            config=thread_config(build_id),
            durability=self._durability,
        )
        snapshot = await self.get(build_id)
        _log.info(
            "world.build_reviewed",
            build_id=str(build_id),
            decision=decision,
            by=by,
            status=snapshot.status,
            refused=len(snapshot.values.get("rejected") or []),
        )
        return snapshot
