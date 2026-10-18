"""Durable execution: where a graph's progress is written, and how safely.

A 15-round run makes a few hundred model calls over twenty minutes on free-tier
rate limits. Losing that to a restart is not acceptable, so every node's state
update is checkpointed — and because it is checkpointed, a crashed run resumes at
the node that failed instead of paying for the whole run again.

Two practical notes:

* **The checkpointer speaks psycopg, the app speaks asyncpg.** Same database,
  different drivers, so the DSN is translated here rather than duplicated in
  settings. One URL stays the source of truth.
* **LangGraph owns its own tables** (`checkpoints`, `checkpoint_writes`,
  `checkpoint_blobs`). They are created by `setup()`, not by our migrations:
  Alembic owns our schema, LangGraph owns its own, and mixing the two means a
  framework upgrade fights a migration. `make migrate` runs both.

Durability is a dial, not a default (`SIMUFISH_GRAPH_DURABILITY`):

* `sync` — the checkpoint is written before the next node starts. Nothing is lost
  on a crash. This is what a real run uses, because a lost round costs quota.
* `async` — written while the next node runs. Faster, with a small window.
* `exit` — written once at the end. Fastest, and useless for recovery; fine for a
  developer re-running a graph in a loop.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.core.config import Settings
from app.core.logging import get_logger

_log = get_logger("app.agents.graph.checkpointer")

#: What `AsyncPostgresSaver` expects of a connection: autocommit because it manages
#: its own transactions, no prepared-statement cache because the pool hands the same
#: statements to different connections, and dict rows because its queries assume them.
_CONNECTION_KWARGS = {"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}


def psycopg_dsn(database_url: str) -> str:
    """Translate the app's SQLAlchemy URL into one psycopg accepts."""
    return database_url.replace("postgresql+asyncpg://", "postgresql://").replace(
        "postgresql+psycopg://", "postgresql://"
    )


@asynccontextmanager
async def checkpointer(settings: Settings) -> AsyncIterator[AsyncPostgresSaver]:
    """A checkpointer bound to the application's database."""
    async with AsyncPostgresSaver.from_conn_string(psycopg_dsn(settings.database_url)) as saver:
        yield saver


@asynccontextmanager
async def pooled_checkpointer(
    settings: Settings, *, max_size: int = 4
) -> AsyncIterator[AsyncPostgresSaver]:
    """A checkpointer for the running application, backed by a connection pool.

    `from_conn_string` hands out a *single* connection, which the saver then
    serialises behind one lock. That is right for a script and wrong for an API:
    two builds suspending at once would queue behind each other for the length of
    a checkpoint write. A pool gives each concurrent graph step its own connection.

    The pool is opened without waiting, so the application still boots when the
    database is down — `/healthz` answers, and a build fails when it is attempted
    rather than at import time.
    """
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        psycopg_dsn(settings.database_url),
        min_size=1,
        max_size=max_size,
        kwargs=_CONNECTION_KWARGS,
        open=False,
    )
    await pool.open(wait=False)
    try:
        yield AsyncPostgresSaver(conn=pool)
    finally:
        await pool.close()


async def setup_checkpointer(settings: Settings) -> None:
    """Create LangGraph's tables. Idempotent, so it is safe in `make migrate`."""
    async with checkpointer(settings) as saver:
        await saver.setup()
    _log.info("checkpointer.ready", database=psycopg_dsn(settings.database_url).rsplit("/", 1)[-1])


def thread_config(run_id: UUID | str, **extra: Any) -> dict[str, Any]:
    """The config that ties a graph execution to a run.

    `thread_id = run_id` is the whole recovery story: a restarted process resumes
    a run by asking for the same thread, and a fork (3.5) branches from one of its
    checkpoints.
    """
    return {"configurable": {"thread_id": str(run_id), **extra}}
