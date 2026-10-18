"""Durable execution: a killed run resumes, and resuming writes nothing twice.

This is the phase's exit criterion, and the only honest way to test it is to
actually kill a process. A child runs a graph whose nodes perform a real
idempotent write and `SIGKILL`s itself mid-node — no exception, no cleanup, no
flush. The parent then resumes the same thread and checks the result.
"""

from __future__ import annotations

import signal
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.agents.graph.checkpointer import (
    checkpointer,
    psycopg_dsn,
    setup_checkpointer,
    thread_config,
)
from app.core.config import Settings
from app.infra.db import Database
from app.infra.models import ToolCallRow
from sqlalchemy import func, select

from tests.integration.crash_child import NODE_COUNT, build_graph

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
KILL_AT = 2


@pytest.fixture(scope="session")
async def checkpoint_tables(database: Settings) -> AsyncIterator[Settings]:
    """LangGraph owns these tables, so they are created here rather than by Alembic."""
    await setup_checkpointer(database)
    yield database


@pytest.fixture
async def db(checkpoint_tables: Settings) -> AsyncIterator[Database]:
    handle = Database(checkpoint_tables.database_url, pool_size=2, max_overflow=0)
    try:
        yield handle
    finally:
        await handle.dispose()


async def side_effect_rows(db: Database, run_id: UUID) -> int:
    async with db.session() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ToolCallRow)
                    .where(ToolCallRow.run_id == run_id)
                )
            ).scalar_one()
        )


def kill_mid_run(
    settings: Settings,
    run_id: UUID,
    *,
    kill_at: int = KILL_AT,
    durability: str = "sync",
) -> int:
    """Run the graph in a child process that kills itself. Returns its exit code."""
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.integration.crash_child",
            settings.database_url,
            str(run_id),
            str(kill_at),
            durability,
        ],
        cwd=ROOT,
        capture_output=True,
        timeout=120,
        check=False,
    )
    return completed.returncode


async def test_a_killed_run_resumes_and_writes_nothing_twice(
    db: Database, checkpoint_tables: Settings
) -> None:
    run_id = uuid4()

    assert kill_mid_run(checkpoint_tables, run_id) == -signal.SIGKILL, "the child did not crash"
    # The killed node's write landed; its state update never did.
    assert await side_effect_rows(db, run_id) == KILL_AT + 1

    async with checkpointer(checkpoint_tables) as saver:
        # kill_at=-1: the restarted process must not die.
        compiled = build_graph(checkpoint_tables, run_id, kill_at=-1).compile(checkpointer=saver)
        before = await compiled.aget_state(thread_config(run_id))

        assert before.next == (f"step_{KILL_AT}",), "resume must restart the node that died"
        assert before.values["done"] == [f"step_{index}" for index in range(KILL_AT)]

        result = await compiled.ainvoke(None, config=thread_config(run_id), durability="sync")

    assert result["done"] == [f"step_{index}" for index in range(NODE_COUNT)]
    # The killed node ran again, and its write was replayed rather than repeated:
    # checkpointing recovers the run, idempotency keeps the world consistent.
    assert await side_effect_rows(db, run_id) == NODE_COUNT


async def test_exit_durability_loses_the_whole_run(
    db: Database, checkpoint_tables: Settings
) -> None:
    """Why runs use `sync`: with `exit`, a crash leaves nothing to resume from.

    `exit` writes one checkpoint when the graph finishes, which a crashed graph
    never does — so the work is paid for and then thrown away. It buys about 0.9ms
    per node on this machine (`make bench-durability`) against nodes that cost
    seconds, which is the trade the default refuses.
    """
    run_id = uuid4()

    assert kill_mid_run(checkpoint_tables, run_id, durability="exit") == -signal.SIGKILL

    async with checkpointer(checkpoint_tables) as saver:
        compiled = build_graph(checkpoint_tables, run_id, kill_at=-1).compile(checkpointer=saver)
        state = await compiled.aget_state(thread_config(run_id))

    assert state.values == {}, "nothing was checkpointed, so there is nothing to resume"
    # The side effects still happened, which is exactly the waste: the run did the
    # work and cannot prove it.
    assert await side_effect_rows(db, run_id) == KILL_AT + 1


async def test_two_runs_cannot_see_each_other_s_progress(
    db: Database, checkpoint_tables: Settings
) -> None:
    """`thread_id = run_id` is the whole isolation story (PRD 11.1)."""
    first, second = uuid4(), uuid4()

    async with checkpointer(checkpoint_tables) as saver:
        compiled = build_graph(checkpoint_tables, first, kill_at=-1).compile(checkpointer=saver)
        await compiled.ainvoke({"done": []}, config=thread_config(first), durability="sync")

        finished = await compiled.aget_state(thread_config(first))
        untouched = await compiled.aget_state(thread_config(second))

    assert len(finished.values["done"]) == NODE_COUNT
    assert untouched.values == {}


async def test_every_node_leaves_a_checkpoint_to_resume_or_fork_from(
    checkpoint_tables: Settings,
) -> None:
    """The history 3.5 forks from, and what makes resume land on the right node."""
    run_id = uuid4()

    async with checkpointer(checkpoint_tables) as saver:
        compiled = build_graph(checkpoint_tables, run_id, kill_at=-1).compile(checkpointer=saver)
        await compiled.ainvoke({"done": []}, config=thread_config(run_id), durability="sync")
        history = [
            snapshot async for snapshot in compiled.aget_state_history(thread_config(run_id))
        ]

    # One per node, plus the initial write.
    assert len(history) >= NODE_COUNT
    # History is newest-first, and each snapshot knows which node comes next.
    assert history[0].next == ()
    assert any(snapshot.next == ("step_3",) for snapshot in history)


def test_the_checkpointer_translates_the_app_s_database_url() -> None:
    """One URL stays the source of truth: the app speaks asyncpg, LangGraph psycopg."""
    assert (
        psycopg_dsn("postgresql+asyncpg://user:pw@localhost:5433/simufish")
        == "postgresql://user:pw@localhost:5433/simufish"
    )
    assert psycopg_dsn("postgresql://already/fine") == "postgresql://already/fine"
