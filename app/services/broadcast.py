"""Commit referee effects/snapshot together, then deliver only committed events to memory."""

from collections.abc import Sequence
from dataclasses import asdict
from typing import Protocol
from uuid import UUID, uuid4

from app.agents.middleware import LLMPipeline
from app.core.logging import get_logger
from app.domain.broadcast import (
    BroadcastReceipt,
    MemoryDelivery,
    RoundSnapshot,
    TokenUsage,
    batch_fingerprint,
    make_snapshot,
)
from app.domain.deliberation import DeliberationBatch
from app.domain.events import Event
from app.domain.referee import resolve_round
from app.domain.scheduling import Schedule
from app.domain.stream import StreamMessage
from app.infra.db import Database
from app.infra.models import ManagedRunRow
from app.infra.repositories.broadcast import BroadcastRepository, receipt
from app.infra.repositories.referee import RefereeRepository
from app.infra.repositories.stream import StreamRepository
from app.infra.run_lock import owns_run
from app.llm.budget import call_context
from app.memory.write import WriteResult
from app.services.referee import RoundConflict

_log = get_logger("app.services.broadcast")


class RoundMemoryWriter(Protocol):
    async def write_round(
        self, *, run_id: UUID, round_number: int, events: Sequence[Event], roster: dict[str, str]
    ) -> WriteResult: ...


class BroadcastPending(RuntimeError):
    """Complete/retry prior memory delivery before advancing the run."""


class BroadcastInProgress(BroadcastPending):
    """Another worker holds the unexpired delivery lease."""


class BroadcastLeaseLost(BroadcastPending):
    """A stale worker must not finalize another worker's delivery."""


class BroadcastService:
    def __init__(
        self,
        db: Database,
        pipeline: LLMPipeline,
        memory: RoundMemoryWriter,
        *,
        lease_seconds: int = 300,
    ) -> None:
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, int)
            or not 30 <= lease_seconds <= 3600
        ):
            raise ValueError("delivery lease must last 30-3600 seconds")
        self._db, self._pipeline, self._memory = db, pipeline, memory
        self._lease_seconds = lease_seconds

    async def snapshot(self, run_id: UUID, round_number: int) -> BroadcastReceipt:
        async with self._db.session() as session:
            row = await BroadcastRepository(session, run_id).get(round_number)
            if row is None:
                raise ValueError("round snapshot does not exist")
            return receipt(row)

    async def resolve_and_broadcast(
        self, batch: DeliberationBatch, schedule: Schedule, *, deliver_memory: bool = True
    ) -> BroadcastReceipt:
        await self._require_owner(batch.request.run_id)
        batch = DeliberationBatch.model_validate_json(batch.model_dump_json())
        schedule = Schedule.model_validate_json(schedule.model_dump_json())
        run_id, number = batch.request.run_id, batch.request.round_number
        fingerprint = batch_fingerprint(batch, schedule)
        # Ledger IO is outside the world-state transaction. No provider/model
        # calls occur while the referee run lock is held.
        usage = TokenUsage.of(await self._pipeline.router.ledger.entries_for_run(run_id))
        async with self._db.session() as session:
            referee = RefereeRepository(session, run_id)
            run, before = await referee.load(lock=True)
            repo = BroadcastRepository(session, run_id)
            existing = await repo.get(number)
            if existing is not None:
                if existing.fingerprint != fingerprint:
                    raise RoundConflict("round snapshot has different proposals or schedule")
                if existing.memory_status == "complete":
                    return receipt(existing)
            else:
                if schedule.seed != run.seed or len(schedule.selections) > schedule.active_set_size:
                    raise ValueError("schedule must obey its cap and this run's seed")
                if len({s.agent_id for s in schedule.selections}) != len(schedule.selections):
                    raise ValueError("schedule selects an agent twice")
                if await referee.receipt(number) is not None:
                    raise RoundConflict("round was resolved outside the snapshot/broadcast path")
                previous: RoundSnapshot | None = None
                if number > 1:
                    prior = await repo.get(number - 1)
                    if prior is None or prior.memory_status != "complete":
                        raise BroadcastPending("previous round memory delivery is incomplete")
                    previous = RoundSnapshot.model_validate(prior.snapshot)
                result = resolve_round(run, before, batch.request)
                snapshot = make_snapshot(
                    batch,
                    schedule,
                    result,
                    before=before,
                    roster=run.world.agent_ids,
                    usage=usage,
                    previous=previous,
                )
                await referee.save(result)
                await repo.add(snapshot, fingerprint)
                messages = [
                    StreamMessage(
                        key=f"action:{number}:{turn.agent_id}",
                        kind="action",
                        round_number=number,
                        data=turn.model_dump(mode="json"),
                    )
                    for turn in batch.turns
                ]
                messages.extend(
                    StreamMessage(
                        key=f"event:{event.id}",
                        kind="event",
                        round_number=number,
                        data=event.model_dump(mode="json"),
                    )
                    for event in result.events
                )
                messages.append(
                    StreamMessage(
                        key=f"metrics:{number}",
                        kind="metrics",
                        round_number=number,
                        data=snapshot.metrics.model_dump(mode="json"),
                    )
                )
                await StreamRepository(session, run_id).append(messages)
                await session.commit()
        if not deliver_memory:
            return await self.snapshot(run_id, number)
        return await self.retry_memory(run_id, number)

    async def _require_owner(self, run_id: UUID) -> None:
        if owns_run(run_id):
            return
        async with self._db.session() as session:
            if await session.get(ManagedRunRow, run_id) is not None:
                raise RoundConflict("managed run writes require its exclusive worker")

    async def retry_memory(self, run_id: UUID, round_number: int) -> BroadcastReceipt:
        await self._require_owner(run_id)
        token = uuid4()
        async with self._db.session() as session:
            repo = BroadcastRepository(session, run_id)
            row = await repo.get(round_number)
            if row is None:
                raise ValueError("round snapshot does not exist")
            if row.memory_status == "complete":
                return receipt(row)
            snapshot = RoundSnapshot.model_validate(row.snapshot)
            run, _ = await RefereeRepository(session, run_id).load()
            if not await repo.claim(round_number, token, self._lease_seconds):
                # A concurrent completion may have won between the read and claim.
                await session.refresh(row)
                if row.memory_status == "complete":
                    return receipt(row)
                raise BroadcastInProgress("round memory delivery is already in progress")
            previous = await repo.get(round_number - 1) if round_number > 1 else None
            prior_usage = (
                RoundSnapshot.model_validate(previous.snapshot).usage_total
                if previous
                else TokenUsage()
            )
            await session.commit()
        try:
            # The referee receipt and pending delivery are durable before any
            # memory model/embedding work. Retries only reuse these resolved events.
            with call_context(run_id=run_id, round=round_number):
                written = await self._memory.write_round(
                    run_id=run_id,
                    round_number=round_number,
                    events=snapshot.result.events,
                    roster={p.agent_id: p.archetype for p in run.world.agent_profiles},
                )
            usage = TokenUsage.of(await self._pipeline.router.ledger.entries_for_run(run_id))
            final = snapshot.model_copy(
                update={"usage_total": usage, "usage_round": usage.since(prior_usage)}
            )
            memory_result = MemoryDelivery.model_validate(asdict(written))
            async with self._db.session() as session:
                repo = BroadcastRepository(session, run_id)
                if not await repo.complete(round_number, token, final, memory_result):
                    raise BroadcastLeaseLost("memory delivery lease was replaced")
                await StreamRepository(session, run_id).append(
                    [
                        StreamMessage(
                            key=f"round_done:{round_number}",
                            kind="round_done",
                            round_number=round_number,
                            data={
                                "usage_total": usage.model_dump(mode="json"),
                                "usage_round": final.usage_round.model_dump(mode="json"),
                                "memory_result": memory_result.model_dump(mode="json"),
                            },
                        )
                    ]
                )
                await session.commit()
            _log.info(
                "simulation.round_broadcast",
                run_id=str(run_id),
                round=round_number,
                events=len(snapshot.result.events),
                memories_written=written.written,
            )
        except BaseException as error:
            # Includes cooperative cancellation; fencing keeps a stale cleanup
            # from resetting a newer worker's lease or completed receipt.
            async with self._db.session() as session:
                await BroadcastRepository(session, run_id).release(
                    round_number, token, type(error).__name__
                )
                await session.commit()
            raise
        return await self.snapshot(run_id, round_number)
