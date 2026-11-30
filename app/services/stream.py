"""Bounded durable backfill followed by bus wakeups and cross-process polling."""

import asyncio
from collections.abc import AsyncIterator
from time import monotonic
from uuid import UUID

from app.core.errors import DomainValidationError, NotFoundError
from app.domain.stream import cursor_for
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.infra.repositories.stream import StreamRepository


class RunStreamService:
    def __init__(
        self,
        db: Database,
        bus: RunEventBus,
        *,
        heartbeat_seconds: float = 15,
        poll_seconds: float = 1,
    ) -> None:
        if heartbeat_seconds <= 0 or poll_seconds <= 0:
            raise ValueError("stream intervals must be positive")
        self._db, self._bus = db, bus
        self._heartbeat, self._poll = heartbeat_seconds, poll_seconds

    async def validate(self, run_id: UUID, last_event_id: str | None) -> int:
        try:
            cursor = cursor_for(run_id, last_event_id)
        except ValueError as error:
            raise DomainValidationError(str(error)) from error
        async with self._db.session() as session:
            repo = StreamRepository(session, run_id)
            if not await repo.exists():
                raise NotFoundError("Run not found.")
            if cursor and not await repo.contains(cursor):
                raise DomainValidationError("Last-Event-ID is not a committed event in this run.")
        return cursor

    async def terminal_at(self, run_id: UUID, cursor: int) -> bool:
        async with self._db.session() as session:
            records = await StreamRepository(session, run_id).after(cursor - 1, limit=1)
        return bool(records and records[0].sequence == cursor and records[0].kind == "run_done")

    async def frames(self, run_id: UUID, *, cursor: int = 0) -> AsyncIterator[str]:
        # Register before backfill; clear BEFORE reading so a concurrent commit
        # cannot disappear in the query-to-wait handoff. No producer/task per client.
        with self._bus.subscribe(run_id) as wakeup:
            heartbeat_at = monotonic() + self._heartbeat
            while not self._bus.closed:
                wakeup.clear()
                async with self._db.session() as session:
                    repo = StreamRepository(session, run_id)
                    records = await repo.after(cursor)
                    if not records and cursor:
                        # Reconnecting at run_done closes immediately, rather than
                        # parking forever after the terminal frame was acknowledged.
                        previous = await repo.after(cursor - 1, limit=1)
                        if previous and previous[0].kind == "run_done":
                            return
                for record in records:
                    yield record.frame()
                    cursor = record.sequence
                    if record.kind == "run_done":
                        return
                    if monotonic() >= heartbeat_at:
                        yield ": heartbeat\n\n"
                        heartbeat_at = monotonic() + self._heartbeat
                if records:
                    continue
                remaining = heartbeat_at - monotonic()
                if remaining <= 0:
                    yield ": heartbeat\n\n"
                    heartbeat_at = monotonic() + self._heartbeat
                    remaining = self._heartbeat
                try:
                    async with asyncio.timeout(min(self._poll, remaining)):
                        await wakeup.wait()
                except TimeoutError:
                    pass
