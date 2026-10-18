"""A graph run that kills its own process mid-flight, for the recovery test.

Not a test module (pytest ignores it by `--ignore` in the test that uses it): it
is the *first* process of a two-process scenario. It runs a graph whose nodes
perform a real, idempotent side effect, then `SIGKILL`s itself at a chosen node —
no cleanup, no unwinding, nothing flushed. The parent then resumes the same
thread and checks the run finished exactly once.

    python -m tests.integration.crash_child <database_url> <run_id> <kill_at> [durability]
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from typing import Annotated, Any, TypedDict, cast
from uuid import UUID

from app.agents.graph.checkpointer import checkpointer, thread_config
from app.core.config import Durability, Settings
from langgraph.graph import END, START, StateGraph

NODE_COUNT = 5


class CrashState(TypedDict):
    done: Annotated[list[str], lambda current, incoming: [*(current or []), *(incoming or [])]]


async def record_step(settings: Settings, run_id: UUID, step: int) -> None:
    """The side effect: one row per step, written idempotently.

    Uses the Phase 2.3 tool belt rather than a bare insert, because "resumes with
    no duplicate side effects" is precisely the interaction between checkpointing
    and idempotent writes.
    """
    from app.agents.tools import Tool, ToolBelt
    from app.infra.db import Database
    from app.infra.repositories.tool_calls import PostgresToolCallLog
    from app.llm.budget import call_context
    from pydantic import BaseModel
    from sqlalchemy.ext.asyncio import AsyncSession

    class StepArgs(BaseModel):
        step: int

    db = Database(settings.database_url, pool_size=2, max_overflow=0)
    try:

        async def handler(args: StepArgs, session: AsyncSession) -> dict[str, Any]:
            # The write *is* the tool-call record: one row per (run, round, args).
            return {"step": args.step}

        tool = Tool(
            name="record_step",
            description="Record that a step completed.",
            args=StepArgs,
            handler=handler,
            mutates=True,
        )
        with call_context(run_id=run_id, round=step, agent_id="crash_test"):
            belt = ToolBelt(tools=[tool], log=PostgresToolCallLog(db), db=db)
            result = await belt.invoke("record_step", {"step": step})
            assert result.ok, result.message
    finally:
        await db.dispose()


def build_graph(settings: Settings, run_id: UUID, kill_at: int) -> Any:
    graph: StateGraph[CrashState, None, CrashState, CrashState] = StateGraph(CrashState)

    def make_node(step: int) -> Any:
        async def node(state: CrashState) -> dict[str, Any]:
            await record_step(settings, run_id, step)
            if step == kill_at:
                sys.stdout.write(f"killing self at step {step}\n")
                sys.stdout.flush()
                # No exception, no cleanup: the harshest thing that can happen.
                os.kill(os.getpid(), signal.SIGKILL)
            return {"done": [f"step_{step}"]}

        return node

    previous = START
    for step in range(NODE_COUNT):
        name = f"step_{step}"
        graph.add_node(name, make_node(step))
        graph.add_edge(previous, name)
        previous = name
    graph.add_edge(previous, END)
    return graph


async def main(
    database_url: str, run_id: UUID, kill_at: int, durability: Durability = "sync"
) -> None:
    settings = Settings(database_url=database_url, graph_durability=durability)
    async with checkpointer(settings) as saver:
        compiled = build_graph(settings, run_id, kill_at).compile(checkpointer=saver)
        await compiled.ainvoke({"done": []}, config=thread_config(run_id), durability=durability)


if __name__ == "__main__":
    mode: Durability = cast("Durability", sys.argv[4]) if len(sys.argv) > 4 else "sync"
    asyncio.run(main(sys.argv[1], UUID(sys.argv[2]), int(sys.argv[3]), mode))
