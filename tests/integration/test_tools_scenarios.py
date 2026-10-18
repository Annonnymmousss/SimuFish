"""The scenario tools against real rows, and the persistent call log."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.agents.tools import Tool, ToolBelt, ToolFailure
from app.agents.tools.scenarios import scenario_tools
from app.core.config import Settings
from app.domain.scenario import ScenarioDraft
from app.domain.tools import ToolCallKey, ToolResult, hash_args
from app.infra.db import Database
from app.infra.models import ScenarioRow, ToolCallRow
from app.infra.repositories.scenarios import ScenarioRepository
from app.infra.repositories.tool_calls import PostgresToolCallLog
from app.llm.budget import call_context
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

PROMPT = "A new AI HR-tech startup enters the Indian SMB market at 999 INR per seat."


@pytest.fixture
async def db(database: Settings):
    handle = Database(database.database_url, pool_size=2, max_overflow=0)
    try:
        yield handle
    finally:
        await handle.dispose()


async def seed(db: Database, title: str, prompt: str = PROMPT, docs: tuple[str, ...] = ()) -> str:
    async with db.session() as session:
        scenario = await ScenarioRepository(session).add(
            ScenarioDraft(title=title, prompt=prompt, seed_docs=docs)
        )
        await session.commit()
    return str(scenario.id)


async def test_get_scenario_returns_what_an_agent_needs(db: Database) -> None:
    scenario_id = await seed(db, "AI HR-tech entrant", docs=("competitor memo",))
    belt = ToolBelt(tools=scenario_tools(db))

    result = await belt.invoke("get_scenario", {"scenario_id": scenario_id})

    assert result.ok and result.data
    assert result.data["title"] == "AI HR-tech entrant"
    assert result.data["prompt"] == PROMPT
    assert result.data["seed_doc_count"] == 1
    assert "seed_docs" not in result.data, "long documents are opt-in"


async def test_seed_documents_are_opt_in(db: Database) -> None:
    scenario_id = await seed(db, "With docs", docs=("memo one", "memo two"))
    belt = ToolBelt(tools=scenario_tools(db))

    result = await belt.invoke(
        "get_scenario", {"scenario_id": scenario_id, "include_seed_docs": True}
    )
    assert result.data and result.data["seed_docs"] == ["memo one", "memo two"]


async def test_a_missing_scenario_is_named_rather_than_a_generic_failure(db: Database) -> None:
    """`not_found` tells the model to look for another id; `tool_error` would not."""
    belt = ToolBelt(tools=scenario_tools(db))
    result = await belt.invoke("get_scenario", {"scenario_id": str(uuid4())})

    assert result.ok is False
    assert result.error_code == "not_found"
    assert result.retryable is False, "retrying the same missing id cannot help"
    assert result.message and "search_scenarios" in result.message


async def test_a_malformed_id_never_reaches_the_database(db: Database) -> None:
    belt = ToolBelt(tools=scenario_tools(db))
    result = await belt.invoke("get_scenario", {"scenario_id": "not-a-uuid"})

    assert result.error_code == "invalid_arguments"
    assert result.retryable is True
    assert belt.calls_made == 0


async def test_search_finds_scenarios_by_title_or_prompt(db: Database) -> None:
    await seed(db, "HR-tech entrant")
    await seed(db, "Unrelated", prompt="An open-source model vendor launches a paid cloud tier.")
    belt = ToolBelt(tools=scenario_tools(db))

    by_title = await belt.invoke("search_scenarios", {"query": "hr-tech"})
    assert by_title.data and by_title.data["count"] == 1

    by_prompt = await belt.invoke("search_scenarios", {"query": "open-source"})
    assert by_prompt.data and by_prompt.data["count"] == 1
    assert by_prompt.data["scenarios"][0]["title"] == "Unrelated"


async def test_search_returns_previews_not_whole_prompts(db: Database) -> None:
    await seed(db, "Long", prompt="x" * 2_000)
    belt = ToolBelt(tools=scenario_tools(db))

    result = await belt.invoke("search_scenarios", {"query": "Long"})
    assert result.data
    assert len(result.data["scenarios"][0]["preview"]) == 600


async def test_search_respects_its_limit(db: Database) -> None:
    for index in range(4):
        await seed(db, f"Market entry {index}")
    belt = ToolBelt(tools=scenario_tools(db))

    result = await belt.invoke("search_scenarios", {"query": "Market entry", "limit": 2})
    assert result.data and result.data["count"] == 2


# ------------------------------------------------------------- the persistent log


async def test_a_mutating_call_is_replayed_from_postgres(db: Database) -> None:
    """The point of the table: a crashed round replays without writing twice."""
    log = PostgresToolCallLog(db)
    key = ToolCallKey(
        tool="append_note", args_hash="deadbeef", run_id=uuid4(), round=3, agent_id="a1"
    )

    assert await log.get(key) is None
    await log.record(key, ToolResult.succeeded(note_id="n_1"), store_data=True)

    replayed = await log.get(key)
    assert replayed and replayed.ok and replayed.data == {"note_id": "n_1"}


async def test_recording_the_same_call_twice_is_a_no_op(db: Database) -> None:
    log = PostgresToolCallLog(db)
    key = ToolCallKey(tool="t", args_hash="abc", run_id=uuid4(), round=1, agent_id="a1")

    await log.record(key, ToolResult.succeeded(value=1), store_data=True)
    await log.record(key, ToolResult.succeeded(value=2), store_data=True)

    replayed = await log.get(key)
    assert replayed and replayed.data == {"value": 1}, "the first result wins"


async def test_read_only_calls_are_logged_without_their_payload(db: Database) -> None:
    log = PostgresToolCallLog(db)
    key = ToolCallKey(tool="get_scenario", args_hash="xyz", run_id=uuid4(), round=1, agent_id="a1")

    await log.record(key, ToolResult.succeeded(title="secret"), store_data=False)
    recorded = await log.get(key)
    assert recorded and recorded.ok is True and recorded.data is None


async def test_calls_outside_a_run_are_not_stored(db: Database) -> None:
    log = PostgresToolCallLog(db)
    key = ToolCallKey(tool="t", args_hash="abc")

    await log.record(key, ToolResult.succeeded(), store_data=True)
    assert await log.get(key) is None


async def test_the_belt_uses_the_persistent_log_end_to_end(db: Database) -> None:
    scenario_id = await seed(db, "Logged lookup")
    log = PostgresToolCallLog(db)
    run = uuid4()

    with call_context(run_id=run, round=2, agent_id="world_builder"):
        belt = ToolBelt(tools=scenario_tools(db), log=log)
        assert (await belt.invoke("get_scenario", {"scenario_id": scenario_id})).ok

    recorded = await log.get(
        ToolCallKey(
            tool="get_scenario",
            args_hash=hash_args({"scenario_id": scenario_id, "include_seed_docs": False}),
            run_id=run,
            round=2,
            agent_id="world_builder",
        )
    )
    assert recorded is not None and recorded.ok is True


# ------------------------------------------------- exactly-once mutating tools


class RenameArgs(BaseModel):
    scenario_id: UUID
    title: str = Field(min_length=1, max_length=200)


def rename_tool(executions: list[str], *, crash_after_write: bool = False) -> Tool[RenameArgs]:
    """A real write, defined here because no product tool mutates yet.

    Takes the belt's session: the rename and its idempotency record must commit
    together or not at all.
    """

    async def handler(args: RenameArgs, session: AsyncSession) -> Mapping[str, Any]:
        row = await session.get(ScenarioRow, args.scenario_id)
        if row is None:
            raise ToolFailure("not_found", f"no scenario {args.scenario_id}")
        row.title = args.title
        await session.flush()
        executions.append(args.title)
        if crash_after_write:
            # The window the old check-execute-record sequence could not survive.
            raise RuntimeError("process died after writing")
        return {"scenario_id": str(args.scenario_id), "title": args.title}

    return Tool(
        name="rename_scenario",
        description="Rename a scenario.",
        args=RenameArgs,
        handler=handler,
        mutates=True,
    )


async def title_of(db: Database, scenario_id: str) -> str:
    async with db.session() as session:
        row = await session.get(ScenarioRow, UUID(scenario_id))
        assert row is not None
        return row.title


async def test_a_mutating_tool_runs_once_and_is_replayed_afterwards(db: Database) -> None:
    scenario_id = await seed(db, "Before")
    log, run = PostgresToolCallLog(db), uuid4()
    executions: list[str] = []

    for _ in range(3):  # the same round, replayed repeatedly
        with call_context(run_id=run, round=1, agent_id="a1"):
            belt = ToolBelt(tools=[rename_tool(executions)], log=log, db=db)
            result = await belt.invoke(
                "rename_scenario", {"scenario_id": scenario_id, "title": "After"}
            )
            assert result.ok and result.data == {"scenario_id": scenario_id, "title": "After"}

    assert executions == ["After"], "the write must happen exactly once"
    assert await title_of(db, scenario_id) == "After"


async def test_a_crash_after_the_write_leaves_nothing_behind(db: Database) -> None:
    """The window the review found: the write must not survive without its record."""
    scenario_id = await seed(db, "Before")
    log, run = PostgresToolCallLog(db), uuid4()
    executions: list[str] = []

    with call_context(run_id=run, round=1, agent_id="a1"):
        crashing = ToolBelt(tools=[rename_tool(executions, crash_after_write=True)], log=log, db=db)
        failed = await crashing.invoke(
            "rename_scenario", {"scenario_id": scenario_id, "title": "Half-written"}
        )

    assert failed.error_code == "tool_error"
    assert await title_of(db, scenario_id) == "Before", "the write was rolled back"

    key = ToolCallKey(
        tool="rename_scenario",
        args_hash=hash_args({"scenario_id": scenario_id, "title": "Half-written"}),
        run_id=run,
        round=1,
        agent_id="a1",
    )
    assert await log.get(key) is None, "nothing happened, so nothing is recorded"

    # ...and a retry is therefore free to succeed.
    with call_context(run_id=run, round=1, agent_id="a1"):
        retry = ToolBelt(tools=[rename_tool(executions)], log=log, db=db)
        assert (
            await retry.invoke("rename_scenario", {"scenario_id": scenario_id, "title": "Fixed"})
        ).ok
    assert await title_of(db, scenario_id) == "Fixed"


async def test_two_simultaneous_duplicates_produce_one_write(db: Database) -> None:
    """Both callers see an empty log, so the race has to be lost safely.

    Note what serialises this in practice: both transactions update the same row,
    so Postgres row-locks the second until the first commits. (An application-level
    barrier here would deadlock against that lock — the second caller can never
    reach it.) The unique key then catches the duplicate record at commit.
    """
    scenario_id = await seed(db, "Before")
    log, run = PostgresToolCallLog(db), uuid4()
    executions: list[str] = []

    async def attempt() -> Any:
        with call_context(run_id=run, round=1, agent_id="a1"):
            belt = ToolBelt(tools=[rename_tool(executions)], log=log, db=db)
            return await belt.invoke(
                "rename_scenario", {"scenario_id": scenario_id, "title": "Once"}
            )

    first, second = await asyncio.gather(attempt(), attempt())

    assert first.ok and second.ok, "both callers get a usable result"
    assert first.data == second.data == {"scenario_id": scenario_id, "title": "Once"}
    assert await title_of(db, scenario_id) == "Once"

    async with db.session() as session:
        records = (
            await session.execute(
                select(func.count()).select_from(ToolCallRow).where(ToolCallRow.run_id == run)
            )
        ).scalar_one()
    assert records == 1, "one committed record means one committed write"


async def test_losing_the_race_rolls_the_write_back(db: Database) -> None:
    """The rollback branch, forced rather than raced.

    The log is wrapped so the first `get` lies and reports nothing recorded —
    exactly what a concurrent caller sees. The belt therefore executes the write,
    then hits the unique key on commit and must undo it.
    """
    scenario_id = await seed(db, "Winner already renamed this")
    log, run = PostgresToolCallLog(db), uuid4()
    args = {"scenario_id": scenario_id, "title": "Loser"}
    key = ToolCallKey(
        tool="rename_scenario",
        args_hash=hash_args(args),
        run_id=run,
        round=1,
        agent_id="a1",
    )
    # The winner's record, as if its transaction had just committed.
    await log.record_in_own_transaction(key, ToolResult.succeeded(title="Winner"))

    class BlindOnce:
        """Reports an empty log once, then behaves normally."""

        def __init__(self) -> None:
            self.lied = False

        async def get(self, lookup: ToolCallKey) -> ToolResult | None:
            if not self.lied:
                self.lied = True
                return None
            return await log.get(lookup)

        async def record(self, *a: Any, **kw: Any) -> None:
            await log.record(*a, **kw)

        async def record_in(self, session: AsyncSession, k: ToolCallKey, r: ToolResult) -> None:
            await log.record_in(session, k, r)

    executions: list[str] = []
    with call_context(run_id=run, round=1, agent_id="a1"):
        belt = ToolBelt(tools=[rename_tool(executions)], log=BlindOnce(), db=db)
        result = await belt.invoke("rename_scenario", args)

    assert executions == ["Loser"], "the handler ran..."
    assert await title_of(db, scenario_id) == "Winner already renamed this", "...and was undone"
    assert result.ok and result.data == {"title": "Winner"}, "the winner's result is returned"
    assert belt.replays == 1


async def test_a_rejected_mutation_is_not_recorded_so_a_retry_can_succeed(db: Database) -> None:
    log, run = PostgresToolCallLog(db), uuid4()
    executions: list[str] = []
    missing = str(uuid4())

    with call_context(run_id=run, round=1, agent_id="a1"):
        belt = ToolBelt(tools=[rename_tool(executions)], log=log, db=db)
        rejected = await belt.invoke("rename_scenario", {"scenario_id": missing, "title": "x"})

    assert rejected.error_code == "not_found"
    key = ToolCallKey(
        tool="rename_scenario",
        args_hash=hash_args({"scenario_id": missing, "title": "x"}),
        run_id=run,
        round=1,
        agent_id="a1",
    )
    assert await log.get(key) is None


async def test_a_replayed_record_reproduces_the_whole_envelope(db: Database) -> None:
    """error_code alone is a lossy replay: message and retryability matter too."""
    log = PostgresToolCallLog(db)
    key = ToolCallKey(tool="t", args_hash="abc", run_id=uuid4(), round=1, agent_id="a1")

    await log.record(
        key,
        ToolResult.failed("rate_limited", "try again in 30s", retryable=True),
        store_data=False,
    )
    replayed = await log.get(key)

    assert replayed is not None
    assert (replayed.ok, replayed.error_code) == (False, "rate_limited")
    assert replayed.message == "try again in 30s"
    assert replayed.retryable is True
