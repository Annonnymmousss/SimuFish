"""Time travel: reading a thread's history, and starting a new thread from a point in it.

Checkpointing is what 3.3 bought; this is what it pays for beyond crash recovery.
Every node leaves a checkpoint, so the sequence of checkpoints *is* the history of
a build or a run, and any one of them can be the starting point of another.

A checkpoint here describes the moment **before** a node runs: its `next_nodes`
name what would execute, and its values are what that node would see. Forking at
one therefore re-runs that node and everything after it, and nothing before it —
which is the whole economic argument. A 15-round run makes hundreds of model
calls on free-tier limits; comparing two interventions by re-running both from
the top costs twice the quota, while forking at the round the intervention lands
on costs the difference and nothing more.

**Why a fork copies the checkpoint rather than replaying the graph.** LangGraph
can branch a thread in place by invoking with `checkpoint_id` pinned, but a
branch is not addressable: `thread_id` would name two divergent lineages, and an
A/B comparison needs each side to have a name (PRD 11.1). So a fork writes the
source checkpoint under a *new* thread id — the whole checkpoint, every channel
version, so the new thread owns its own data and does not read through to the
thread it came from. Deleting the original cannot take the fork with it, and a
test proves exactly that.

It is also the only way to change a **write-once** channel. `SimState.config`
refuses a second, different value by design, so an intervention cannot be
introduced by updating state mid-run; it has to be introduced at the moment the
state is copied. That is what makes this the mechanism Phase 11's comparison
engine is built on rather than a debugging convenience.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    CheckpointMetadata,
    copy_checkpoint,
)

from app.agents.graph.checkpointer import thread_config
from app.core.errors import NotFoundError
from app.core.logging import get_logger

_log = get_logger("app.agents.graph.timetravel")


@dataclass(frozen=True, slots=True)
class CheckpointRef:
    """One point in a thread's history.

    Deliberately not in `app/domain/`: `step`, `next_nodes` and `source` are
    LangGraph's vocabulary, and the domain layer exists to be free of exactly
    that. What the domain owns is the *world* a checkpoint happens to hold.
    """

    id: str
    #: -1 for the input, then one per super-step.
    step: int
    #: What would run next from here. Empty means the graph had finished.
    next_nodes: tuple[str, ...]
    created_at: str
    #: LangGraph's own label: `input`, `loop`, `update` or `fork`.
    source: str

    @property
    def is_fork(self) -> bool:
        return self.source == "fork"


async def history(
    graph: Any, thread_id: UUID | str, *, limit: int | None = None
) -> list[CheckpointRef]:
    """A thread's checkpoints, newest first, as LangGraph orders them."""
    return [
        CheckpointRef(
            id=snapshot.config["configurable"]["checkpoint_id"],
            step=int((snapshot.metadata or {}).get("step", -1)),
            next_nodes=tuple(snapshot.next),
            created_at=snapshot.created_at or "",
            source=str((snapshot.metadata or {}).get("source", "")),
        )
        async for snapshot in graph.aget_state_history(thread_config(thread_id), limit=limit)
    ]


@dataclass(frozen=True, slots=True)
class ForkPoint:
    """Where a fork was taken from, and what it landed as."""

    #: The checkpoint on the source thread that was copied.
    from_checkpoint_id: str
    #: Its position in the source thread's history, which is the readable part.
    step: int
    #: The checkpoint the copy was written as, on the new thread.
    checkpoint_id: str


async def fork(
    saver: BaseCheckpointSaver[Any],
    *,
    source: UUID | str,
    checkpoint_id: str,
    into: UUID | str,
    overrides: dict[str, Any] | None = None,
) -> ForkPoint:
    """Copy one checkpoint of `source` into a new thread, changing channels on the way.

    The copy carries every channel version, so `new_versions` covers all of them
    and the destination thread ends up with its own copy of every value rather
    than a reference into the thread it was forked from.

    Overrides are written straight onto the channel values, which is both the
    point and the danger: no reducer runs, so a write-once channel can be given a
    new value (an intervention) — and a channel can be given a value its reducer
    would have refused. Callers validate what they pass.
    """
    # `checkpoint_ns` is spelled out because the saver's own API indexes it
    # rather than defaulting it, unlike every call that goes through the graph.
    # The empty namespace is the root graph; subgraphs get their own.
    pinned = cast(
        "RunnableConfig",
        thread_config(source, checkpoint_ns="", checkpoint_id=checkpoint_id),
    )
    found = await saver.aget_tuple(pinned)
    if found is None:
        raise NotFoundError(
            f"Checkpoint {checkpoint_id} does not exist on {source}.",
            details={"thread_id": str(source), "checkpoint_id": checkpoint_id},
        )

    checkpoint = copy_checkpoint(found.checkpoint)
    for channel, value in (overrides or {}).items():
        checkpoint["channel_values"][channel] = value
        # A new value is a new version, and a channel with no version does not
        # exist as far as the graph is concerned — writing the value alone is
        # silently discarded. That is not hypothetical: forking a build created
        # before a channel was added to the state is exactly this case. Plain
        # state channels are not triggers (those are `branch:to:<node>`), so
        # bumping one cannot schedule a node that was not already due.
        checkpoint["channel_versions"][channel] = saver.get_next_version(
            checkpoint["channel_versions"].get(channel), None
        )
    metadata: CheckpointMetadata = {
        **(found.metadata or {}),
        # LangGraph's own word for it, so its tooling reads the lineage the same
        # way ours does.
        "source": "fork",
    }
    written = await saver.aput(
        cast("RunnableConfig", thread_config(into, checkpoint_ns="")),
        checkpoint,
        metadata,
        checkpoint["channel_versions"],
    )
    _log.info(
        "graph.forked",
        source=str(source),
        checkpoint_id=checkpoint_id,
        into=str(into),
        step=metadata.get("step"),
        overrode=sorted(overrides or {}),
    )
    return ForkPoint(
        from_checkpoint_id=checkpoint_id,
        step=metadata.get("step", -1),
        checkpoint_id=str((written.get("configurable") or {})["checkpoint_id"]),
    )
