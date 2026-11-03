"""Core-memory tools against real Postgres: edits, audit, and the leak refusal.

What only the database shows: that an edit and its audit row commit together,
that a replayed round returns the first result instead of editing twice, and that
the leak guard reads what other agents actually hold rather than a list a test
handed it.
"""

from __future__ import annotations

import uuid

import pytest
from app.agents.tools import ToolBelt
from app.agents.tools.core_memory import core_memory_tools
from app.core.config import Settings
from app.domain.memory import MAX_CORE_MEMORY_CHARS, Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.infra.repositories.tool_calls import PostgresToolCallLog
from app.llm.budget import call_context


@pytest.fixture
async def db(database: Settings) -> Database:
    return Database(database.database_url, pool_size=4, max_overflow=0)


def belt(db: Database) -> ToolBelt:
    return ToolBelt(tools=core_memory_tools(db), log=PostgresToolCallLog(db), db=db)


async def remember(
    db: Database,
    scope: MemoryScope,
    text: str,
    *,
    visibility: str = "public",
    round_number: int = 3,
) -> Memory:
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        [stored] = await repository.add(
            [
                Memory(
                    id=uuid.uuid4(),
                    run_id=scope.run_id,
                    agent_id=scope.agent_id,
                    kind="observation",
                    text=text,
                    importance=7,
                    round=round_number,
                    source_event_ids=(f"ev_{uuid.uuid4().hex[:8]}",),
                    provenance={"visibility": visibility, "actor_id": scope.agent_id},
                    valid_from=round_number,
                    dedupe_key=dedupe_key(scope.agent_id, (uuid.uuid4().hex,), text),
                )
            ]
        )
        await session.commit()
    return stored


# -------------------------------------------------------------------- editing


async def test_an_agent_can_write_its_own_block(db: Database) -> None:
    run_id = uuid.uuid4()
    scope = MemoryScope(run_id=run_id, agent_id="buyer_1")

    with call_context(run_id=run_id, agent_id="buyer_1", round=4):
        result = await belt(db).invoke(
            "core_memory_replace",
            {
                "block": "I run a 40-person logistics firm. My ceiling is 1,000 INR a seat.",
                "reason": "setting out who I am at the start of the run",
            },
        )

    assert result.ok, result.message
    assert result.data is not None
    assert result.data["remaining"] == MAX_CORE_MEMORY_CHARS - result.data["characters"]
    async with db.session() as session:
        block = await MemoryRepository(session, scope).core_memory()
    assert "40-person logistics firm" in block.block
    assert block.updated_round == 4


async def test_appending_adds_to_what_is_there(db: Database) -> None:
    run_id = uuid.uuid4()
    scope = MemoryScope(run_id=run_id, agent_id="buyer_1")

    with call_context(run_id=run_id, agent_id="buyer_1", round=4):
        tools = belt(db)
        await tools.invoke(
            "core_memory_replace",
            {"block": "I run a logistics firm.", "reason": "who I am"},
        )
    with call_context(run_id=run_id, agent_id="buyer_1", round=5):
        result = await belt(db).invoke(
            "core_memory_append",
            {"addition": "I now deal mainly with buyer_2.", "reason": "a new relationship"},
        )

    assert result.ok, result.message
    async with db.session() as session:
        block = await MemoryRepository(session, scope).core_memory()
    assert block.block == "I run a logistics firm. I now deal mainly with buyer_2."


async def test_appending_to_a_full_block_is_refused_rather_than_truncated(
    db: Database,
) -> None:
    """A self-summary cut mid-sentence is worse than an edit that failed and
    said why — and the model has a tool for exactly this case."""
    run_id = uuid.uuid4()

    with call_context(run_id=run_id, agent_id="buyer_1", round=4):
        await belt(db).invoke(
            "core_memory_replace",
            {"block": "x" * (MAX_CORE_MEMORY_CHARS - 10), "reason": "filling it"},
        )
    with call_context(run_id=run_id, agent_id="buyer_1", round=5):
        result = await belt(db).invoke(
            "core_memory_append",
            {"addition": "One more sentence that will not fit.", "reason": "trying anyway"},
        )

    assert not result.ok
    assert result.error_code == "block_full"
    assert result.message is not None
    assert "core_memory_replace" in result.message, "the refusal names the way out"


async def test_each_agent_edits_only_its_own_block(db: Database) -> None:
    """The identity comes from the turn's context, so two agents editing in the
    same run cannot reach each other's block."""
    run_id = uuid.uuid4()

    for agent in ("buyer_1", "seller_1"):
        with call_context(run_id=run_id, agent_id=agent, round=4):
            await belt(db).invoke(
                "core_memory_replace",
                {"block": f"I am {agent}.", "reason": "introducing myself"},
            )

    async with db.session() as session:
        for agent in ("buyer_1", "seller_1"):
            block = await MemoryRepository(
                session, MemoryScope(run_id=run_id, agent_id=agent)
            ).core_memory()
            assert block.block == f"I am {agent}."


async def test_a_tool_called_outside_a_turn_is_refused(db: Database) -> None:
    """There is no agent to attribute the edit to, and guessing one would be the
    worst available answer."""
    result = await belt(db).invoke(
        "core_memory_replace", {"block": "I am nobody.", "reason": "no context at all"}
    )

    assert not result.ok
    assert result.error_code == "no_context"


# ---------------------------------------------------------------- the leak guard


async def test_an_edit_quoting_another_agents_private_memory_is_refused(
    db: Database,
) -> None:
    """The sharp end of 5.1's namespace discipline. The block bypasses every
    retrieval filter — it is prepended unconditionally and never passes through
    `nearest()` — so this is the one place a leak can be laundered by hand.
    """
    run_id = uuid.uuid4()
    seller = MemoryScope(run_id=run_id, agent_id="seller_1")
    await remember(
        db,
        seller,
        "Privately: our true floor is 820 INR per seat before we lose money.",
        visibility="private",
    )

    with call_context(run_id=run_id, agent_id="buyer_1", round=5):
        result = await belt(db).invoke(
            "core_memory_replace",
            {
                "block": (
                    "I am a buyer. Their true floor is 820 INR per seat before they "
                    "lose money, so I will push."
                ),
                "reason": "recording what I worked out",
            },
        )

    assert not result.ok
    assert result.error_code == "not_your_memory"
    assert result.message is not None
    assert "820" in result.message, "the refusal names what it objected to"


async def test_an_edit_about_a_public_fact_is_allowed(db: Database) -> None:
    """Two agents in one market should both know that Beta cut its price, and a
    guard that blocked this would be unusable."""
    run_id = uuid.uuid4()
    seller = MemoryScope(run_id=run_id, agent_id="seller_1")
    await remember(db, seller, "I did this: cut our quote to 900 INR a seat.", visibility="public")

    with call_context(run_id=run_id, agent_id="buyer_1", round=5):
        result = await belt(db).invoke(
            "core_memory_replace",
            {
                "block": "I am a buyer. Beta has been cutting its quote all quarter.",
                "reason": "the trend I am negotiating against",
            },
        )

    assert result.ok, result.message


async def test_the_guard_does_not_see_the_future(db: Database) -> None:
    """A private memory another agent will record in round 9 cannot constrain an
    edit made in round 5 — and more to the point, must not be read at all."""
    run_id = uuid.uuid4()
    seller = MemoryScope(run_id=run_id, agent_id="seller_1")
    await remember(
        db,
        seller,
        "Privately: our true floor is 820 INR per seat before we lose money.",
        visibility="private",
        round_number=9,
    )

    with call_context(run_id=run_id, agent_id="buyer_1", round=5):
        result = await belt(db).invoke(
            "core_memory_replace",
            {
                "block": (
                    "I am a buyer. Their true floor is 820 INR per seat before they lose money."
                ),
                "reason": "a guess that happens to be right",
            },
        )

    assert result.ok, "round 5 cannot be checked against a round 9 memory"


async def test_an_agents_own_private_memory_is_fine_to_quote(db: Database) -> None:
    """It is the agent's own view: what it told itself privately is exactly what
    belongs in a self-summary."""
    run_id = uuid.uuid4()
    mine = MemoryScope(run_id=run_id, agent_id="buyer_1")
    await remember(
        db,
        mine,
        "Privately: my board set a hard ceiling of 1,000 INR per seat.",
        visibility="private",
    )

    with call_context(run_id=run_id, agent_id="buyer_1", round=5):
        result = await belt(db).invoke(
            "core_memory_replace",
            {
                "block": "My board set a hard ceiling of 1,000 INR per seat.",
                "reason": "the constraint I must not break",
            },
        )

    assert result.ok, result.message


# ----------------------------------------------------------------- the audit


async def test_an_edit_and_its_audit_row_commit_together(db: Database) -> None:
    """Which is what makes the edit history the roadmap asks for trustworthy:
    there is no window in which the block changed but nothing recorded it."""
    run_id = uuid.uuid4()

    with call_context(run_id=run_id, agent_id="buyer_1", round=4):
        await belt(db).invoke(
            "core_memory_replace",
            {"block": "I run a logistics firm.", "reason": "introducing myself"},
        )

    async with db.session() as session:
        from sqlalchemy import text as sql_text

        rows = (
            await session.execute(
                sql_text(
                    "SELECT tool, agent_id, round FROM tool_calls "
                    "WHERE run_id = :run_id ORDER BY created_at"
                ),
                {"run_id": run_id},
            )
        ).all()

    assert [row.tool for row in rows] == ["core_memory_replace"]
    assert rows[0].agent_id == "buyer_1" and rows[0].round == 4


async def test_a_replayed_edit_does_not_edit_twice(db: Database) -> None:
    """A LangGraph replay re-runs the node. The write and its record share a key,
    so the second call returns the first's result rather than appending again."""
    run_id = uuid.uuid4()
    scope = MemoryScope(run_id=run_id, agent_id="buyer_1")
    arguments = {"addition": "I deal mainly with buyer_2.", "reason": "a new relationship"}

    with call_context(run_id=run_id, agent_id="buyer_1", round=4):
        first_belt = belt(db)
        first = await first_belt.invoke("core_memory_append", arguments)
        second_belt = belt(db)
        second = await second_belt.invoke("core_memory_append", arguments)

    assert first.ok and second.ok
    assert second.data == first.data
    assert second_belt.replays == 1
    async with db.session() as session:
        block = await MemoryRepository(session, scope).core_memory()
    assert block.block.count("buyer_2") == 1, "appended once, not twice"
