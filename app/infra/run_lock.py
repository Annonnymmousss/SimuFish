"""A dedicated session lock fences workers; closing/crashing releases ownership."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

import asyncpg

from app.infra.db import Database


@dataclass
class Ownership:
    run_id: UUID
    active: bool = True


_OWNER: ContextVar[Ownership | None] = ContextVar("managed_run_owner", default=None)


def owns_run(run_id: UUID) -> bool:
    owner = _OWNER.get()
    return owner is not None and owner.run_id == run_id and owner.active


@asynccontextmanager
async def run_lock(db: Database, run_id: UUID) -> AsyncIterator[bool]:
    key = int.from_bytes(sha256(f"run-worker:{run_id}".encode()).digest()[:8], "big", signed=True)
    dsn = db.engine.url.render_as_string(hide_password=False).replace(
        "postgresql+asyncpg://", "postgresql://"
    )
    connection = await asyncpg.connect(dsn)
    owner = Ownership(run_id, active=False)
    worker = asyncio.current_task()

    def lost(_: asyncpg.Connection) -> None:
        owner.active = False
        if worker is not None:
            worker.cancel()

    token = None
    try:
        owner.active = bool(await connection.fetchval("SELECT pg_try_advisory_lock($1)", key))
        if owner.active:
            connection.add_termination_listener(lost)
            token = _OWNER.set(owner)
        yield owner.active
    finally:
        owner.active = False
        connection.remove_termination_listener(lost)
        if token is not None:
            _OWNER.reset(token)
        try:
            await connection.close(timeout=5)
        except BaseException:
            connection.terminate()
            raise
