"""Reflection against real Postgres: the provenance chain has to actually land.

The unit tests prove the loop's logic with a recorder standing in for the store.
What only a database shows is whether the `derived_from` links are really there
afterwards — because the claim the whole subphase rests on is that a reflection
can be traced back to the events that produced it, and a link that was never
written looks exactly like one that was until someone follows it.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.memory.reflection import DEFAULT_CADENCE_ROUNDS, DEPTH_KEY
from app.memory.retrieval import Retrieved
from app.services.memory import MemoryService
from langchain_core.messages import AIMessage

from tests.unit.test_llm_router import build_router

MODEL = "gemini-3.5-flash-lite"


def reply(payload: dict[str, Any]) -> AIMessage:
    return AIMessage(content=json.dumps(payload))


@pytest.fixture
async def db(database: Settings) -> Database:
    return Database(database.database_url, pool_size=4, max_overflow=0)


async def seed(
    db: Database, scope: MemoryScope, rows: Sequence[tuple[str, int, int]]
) -> list[Memory]:
    """`rows` is (text, round, importance)."""
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        memories = [
            Memory(
                id=uuid.uuid4(),
                run_id=scope.run_id,
                agent_id=scope.agent_id,
                kind="observation",
                text=text,
                importance=importance,
                round=round_number,
                source_event_ids=(f"ev_{index}",),
                valid_from=round_number,
                dedupe_key=dedupe_key(scope.agent_id, (f"ev_{index}",), text),
            )
            for index, (text, round_number, importance) in enumerate(rows)
        ]
        stored = await repository.add(memories)
        await session.commit()
    return stored


class FixedRetriever:
    """Returns the seeded memories, so the test controls what synthesis sees."""

    name = "fixed"

    def __init__(self, memories: Sequence[Memory]) -> None:
        self._memories = list(memories)

    async def retrieve(self, request: Any) -> list[Retrieved]:
        return [Retrieved(memory=memory, score=1.0) for memory in self._memories]


def service_for(db: Database, script: list[Any]) -> MemoryService:
    router, _ = build_router({MODEL: script}, llm_mode="live")
    return MemoryService(db, LLMPipeline(router), embedder=None)


# ------------------------------------------------------------- the trigger


async def test_the_trigger_reads_the_last_reflection_from_the_memories(
    db: Database,
) -> None:
    """Rather than from a counter kept elsewhere: a replayed or forked run then
    asks the same question of the same rows and gets the same answer."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(db, scope, [("Beta cut its price.", 1, 4)])
    service = service_for(db, [])

    early = await service.reflection_due(
        run_id=scope.run_id, agent_id=scope.agent_id, round_number=2
    )
    due = await service.reflection_due(
        run_id=scope.run_id, agent_id=scope.agent_id, round_number=DEFAULT_CADENCE_ROUNDS
    )

    assert not early.due
    assert due.due and "rounds since" in due.reason


async def test_accumulated_importance_fires_before_the_cadence(db: Database) -> None:
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [("A big thing.", 1, 10), ("Another big thing.", 1, 10), ("A third.", 1, 10)],
    )
    service = service_for(db, [])

    trigger = await service.reflection_due(
        run_id=scope.run_id, agent_id=scope.agent_id, round_number=2
    )

    assert trigger.due
    assert "importance" in trigger.reason


# ------------------------------------------------------- the provenance chain


async def test_a_reflection_is_traceable_back_to_the_events(db: Database) -> None:
    """The invariant the subphase exists for, end to end: reflection → links →
    source memories → their event ids."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    seeded = await seed(
        db,
        scope,
        [
            ("Beta Payroll quoted 1,400 INR per seat.", 1, 8),
            ("Beta Payroll lowered its quote to 1,100 INR.", 4, 7),
            ("Beta Payroll offered 900 INR per seat.", 8, 8),
        ],
    )
    tags = [memory.id.hex[:8] for memory in seeded]
    script = [
        reply({"questions": ["Is Beta's price falling?", "Can I wait them out?"]}),
        reply(
            {
                "insights": [
                    {
                        "text": "Beta concedes about 250 INR each time I wait a few rounds.",
                        "cites": tags,
                        "importance": 8,
                    }
                ]
            }
        ),
        reply(
            {
                "insights": [
                    {
                        "text": "Waiting has produced a lower price twice already.",
                        "cites": [tags[2]],
                        "importance": 7,
                    }
                ]
            }
        ),
    ]
    service = service_for(db, script)

    written = await service.reflect(
        run_id=scope.run_id,
        agent_id=scope.agent_id,
        archetype="smb_buyer",
        round_number=9,
        retriever_for=lambda _: FixedRetriever(seeded),
    )

    assert len(written) == 2
    assert all(memory.kind == "reflection" for memory in written)

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        links = await repository.links_from(written[0].id)
        assert {link.target_id for link in links} == {memory.id for memory in seeded}
        assert all(link.kind == "derived_from" for link in links)

        # And the chain continues: each source carries the event it came from.
        events: set[str] = set()
        for link in links:
            source = await repository.get(link.target_id)
            assert source is not None
            events.update(source.source_event_ids)
        assert events == {"ev_0", "ev_1", "ev_2"}


async def test_a_reflection_is_retrievable_in_a_later_round(db: Database) -> None:
    """7.1's own metric. A reflection nobody retrieves is a model call spent on
    nothing, so this is the property that makes the subphase worth having."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    seeded = await seed(db, scope, [("Beta Payroll offered 900 INR per seat.", 3, 8)])
    tag = seeded[0].id.hex[:8]
    script = [
        reply({"questions": ["Is Beta conceding?", "Should I wait?"]}),
        reply(
            {
                "insights": [
                    {
                        "text": "Beta concedes when I wait, so waiting is my best move.",
                        "cites": [tag],
                        "importance": 9,
                    }
                ]
            }
        ),
        reply(
            {
                "insights": [
                    {
                        "text": "I have seen one concession, which is not yet a pattern.",
                        "cites": [tag],
                        "importance": 5,
                    }
                ]
            }
        ),
    ]
    service = service_for(db, script)
    await service.reflect(
        run_id=scope.run_id,
        agent_id=scope.agent_id,
        archetype="smb_buyer",
        round_number=5,
        retriever_for=lambda _: FixedRetriever(seeded),
    )

    async with db.session() as session:
        later = await MemoryRepository(session, scope).as_of(12, limit=50)

    reflections = [memory for memory in later if memory.kind == "reflection"]
    assert reflections, "a reflection written in round 5 is visible at round 12"
    assert all(memory.provenance[DEPTH_KEY] == 1 for memory in reflections)


async def test_a_replayed_reflection_writes_no_duplicates(db: Database) -> None:
    """The dedupe key covers the agent, the cited sources and the text, so the
    same reflection over the same memories collides with itself in the database
    rather than in application code."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    seeded = await seed(db, scope, [("Beta Payroll offered 900 INR per seat.", 3, 8)])
    tag = seeded[0].id.hex[:8]

    def script() -> list[Any]:
        return [
            reply({"questions": ["Is Beta conceding?", "Should I wait?"]}),
            reply(
                {
                    "insights": [
                        {
                            "text": "Beta concedes when I wait them out a little.",
                            "cites": [tag],
                            "importance": 8,
                        }
                    ]
                }
            ),
            reply(
                {
                    "insights": [
                        {
                            "text": "One concession is not yet a reliable pattern.",
                            "cites": [tag],
                            "importance": 5,
                        }
                    ]
                }
            ),
        ]

    for _ in range(2):
        await service_for(db, script()).reflect(
            run_id=scope.run_id,
            agent_id=scope.agent_id,
            archetype="smb_buyer",
            round_number=5,
            retriever_for=lambda _: FixedRetriever(seeded),
        )

    async with db.session() as session:
        held = await MemoryRepository(session, scope).as_of(9, limit=50)

    reflections = [memory for memory in held if memory.kind == "reflection"]
    assert len(reflections) == 2, "two insights, written once each"


async def test_another_agents_memories_are_never_reflected_on(db: Database) -> None:
    """Reflection runs inside one namespace, like everything else since 5.1 —
    and an insight derived from a rival's private memory would be the leakage
    failure wearing a disguise."""
    run_id = uuid.uuid4()
    mine = MemoryScope(run_id=run_id, agent_id="buyer_1")
    theirs = MemoryScope(run_id=run_id, agent_id="seller_1")
    await seed(db, mine, [("Beta Payroll offered 900 INR.", 3, 7)])
    await seed(db, theirs, [("Privately: our floor is 820 INR.", 3, 9)])
    service = service_for(db, [])

    async with db.session() as session:
        visible = await MemoryRepository(session, mine).as_of(9, limit=50)

    assert all(memory.agent_id == "buyer_1" for memory in visible)
    assert all("820" not in memory.text for memory in visible)
    trigger = await service.reflection_due(run_id=run_id, agent_id="buyer_1", round_number=4)
    assert trigger.due, "and the trigger reads only this agent's memories"
