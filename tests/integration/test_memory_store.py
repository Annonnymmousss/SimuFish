"""The memory schema against real Postgres: scoping, idempotency, two clocks.

The test that matters most here is the leakage one. An agent reading a
competitor's private memory produces output that looks exactly like good
inference, so nothing downstream can detect it — which means the only place it can
be caught is here, by asserting that a repository scoped to one agent cannot
return another's rows however it is asked.

Everything else is the schema doing its own enforcement. The domain objects check
the same rules, and both layers check on purpose: the domain is what the write
path builds, the constraint is what survives a caller who bypassed it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.core.config import Settings
from app.domain.memory import Belief, Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from sqlalchemy import text as sql
from sqlalchemy.exc import DBAPIError, IntegrityError

pytestmark = pytest.mark.integration

RUN = uuid4()
OTHER_RUN = uuid4()


@pytest.fixture
async def db(database: Settings) -> AsyncIterator[Database]:
    handle = Database(database.database_url, pool_size=2, max_overflow=0)
    try:
        yield handle
    finally:
        await handle.dispose()


def scope(agent: str = "buyer_1", run: UUID = RUN) -> MemoryScope:
    return MemoryScope(run_id=run, agent_id=agent)


def memory(where: MemoryScope, text: str = "Beta cut its price.", **overrides: Any) -> Memory:
    events = tuple(overrides.pop("source_event_ids", ("e1",)))
    return Memory.model_validate(
        {
            "id": uuid4(),
            "run_id": where.run_id,
            "agent_id": where.agent_id,
            "kind": "observation",
            "text": text,
            "importance": 6,
            "round": 2,
            "valid_from": 2,
            "source_event_ids": events,
            "dedupe_key": dedupe_key(where.agent_id, events, text),
            **overrides,
        }
    )


# ------------------------------------------------------------------- no leakage


async def test_a_repository_cannot_read_another_agents_memories(db: Database) -> None:
    """The property that cannot be checked anywhere else: an agent acting on what
    a competitor privately knew is indistinguishable from good inference."""
    async with db.session() as session:
        mine, theirs = scope("buyer_1"), scope("rival_1")
        await MemoryRepository(session, mine).add([memory(mine, "I saw a price cut.")])
        await MemoryRepository(session, theirs).add([memory(theirs, "I plan to cut prices.")])
        await session.commit()

        reader = MemoryRepository(session, mine)
        assert await reader.count() == 1
        assert [m.text for m in await reader.open_memories()] == ["I saw a price cut."]
        assert [m.text for m in await reader.as_of(2)] == ["I saw a price cut."]


async def test_knowing_the_id_is_not_enough_to_read_it(db: Database) -> None:
    """Scoping is not only applied to list queries. A direct `get` by id is the
    obvious hole in a convention-based filter, so it goes through the same one."""
    async with db.session() as session:
        theirs = scope("rival_1")
        [secret] = await MemoryRepository(session, theirs).add([memory(theirs, "A secret.")])
        await session.commit()

        assert await MemoryRepository(session, scope("buyer_1")).get(secret.id) is None
        assert await MemoryRepository(session, theirs).get(secret.id) is not None


async def test_the_same_agent_in_another_run_is_another_namespace(db: Database) -> None:
    """Cross-run leakage would make an A/B comparison meaningless in the same way."""
    async with db.session() as session:
        here, there = scope("buyer_1", RUN), scope("buyer_1", OTHER_RUN)
        await MemoryRepository(session, here).add([memory(here, "Run A observation.")])
        await session.commit()

        assert await MemoryRepository(session, there).count() == 0


async def test_a_memory_built_for_another_agent_is_refused_at_the_door(db: Database) -> None:
    """Even a caller who assembled it correctly elsewhere cannot write it here."""
    async with db.session() as session:
        repo = MemoryRepository(session, scope("buyer_1"))

        with pytest.raises(ValueError, match="scoped to"):
            await repo.add([memory(scope("rival_1"))])


async def test_a_link_cannot_join_two_agents_memories(db: Database) -> None:
    """The subtle leak: a graph edge that lets a traversal walk out of a namespace."""
    async with db.session() as session:
        mine, theirs = scope("buyer_1"), scope("rival_1")
        [ours] = await MemoryRepository(session, mine).add([memory(mine, "Mine.")])
        [other] = await MemoryRepository(session, theirs).add([memory(theirs, "Theirs.")])
        await session.commit()

        link = await MemoryRepository(session, mine).link(ours.id, other.id, "contradicts")

        assert link is None, "an endpoint outside the scope is not linkable"


# ------------------------------------------------------------------ idempotency


async def test_writing_a_round_twice_creates_no_duplicates(db: Database) -> None:
    """Phase 5's exit criterion in miniature, and the reason the dedupe key omits
    the round: a replay recomputes the same keys and must collide."""
    async with db.session() as session:
        mine = scope("buyer_1")
        batch = [memory(mine, "One."), memory(mine, "Two.")]

        first = await MemoryRepository(session, mine).add(batch)
        second = await MemoryRepository(session, mine).add(batch)
        await session.commit()

        assert len(first) == 2
        assert second == [], "the second write inserted nothing"
        assert await MemoryRepository(session, mine).count() == 2


async def test_two_agents_may_remember_the_same_sentence(db: Database) -> None:
    """The key is per agent, because the same public event is a real memory for
    each of them."""
    async with db.session() as session:
        mine, theirs = scope("buyer_1"), scope("rival_1")
        await MemoryRepository(session, mine).add([memory(mine, "Prices moved.")])
        await MemoryRepository(session, theirs).add([memory(theirs, "Prices moved.")])
        await session.commit()

        assert await MemoryRepository(session, mine).count() == 1
        assert await MemoryRepository(session, theirs).count() == 1


async def test_the_database_refuses_a_duplicate_key_even_without_the_guard(
    db: Database,
) -> None:
    """The constraint is the arbiter, not the application's check: two workers can
    both find nothing and both decide to insert."""
    async with db.session() as session:
        mine = scope("buyer_1")
        one = memory(mine, "Only once.")
        await MemoryRepository(session, mine).add([one])
        await session.commit()

        with pytest.raises(IntegrityError):
            await session.execute(
                sql(
                    "INSERT INTO memories (id, run_id, agent_id, kind, text, importance, round,"
                    " valid_from, dedupe_key) VALUES (:id, :run, :agent, 'observation', 'x', 5,"
                    " 2, 2, :key)"
                ),
                {
                    "id": uuid4(),
                    "run": mine.run_id,
                    "agent": mine.agent_id,
                    "key": one.dedupe_key,
                },
            )
        await session.rollback()


# -------------------------------------------------------------------- two clocks


async def test_closing_a_memory_keeps_it_answerable_about_the_past(db: Database) -> None:
    """World time against system time: the row stays, so a question about an
    earlier round still sees what the agent believed then."""
    async with db.session() as session:
        mine = scope("buyer_1")
        repo = MemoryRepository(session, mine)
        [held] = await repo.add([memory(mine, "Beta will not cut prices.", round=2, valid_from=2)])
        [learned] = await repo.add([memory(mine, "Beta cut prices.", round=6, valid_from=6)])
        await session.commit()

        assert await repo.close(held.id, at_round=6, superseded_by=learned.id)
        await session.commit()

        assert [m.text for m in await repo.open_memories()] == ["Beta cut prices."]
        assert [m.text for m in await repo.as_of(4)] == ["Beta will not cut prices."]
        assert {m.text for m in await repo.as_of(6)} == {"Beta cut prices."}


async def test_closing_someone_elses_memory_does_nothing(db: Database) -> None:
    async with db.session() as session:
        theirs = scope("rival_1")
        [other] = await MemoryRepository(session, theirs).add([memory(theirs)])
        await session.commit()

        closed = await MemoryRepository(session, scope("buyer_1")).close(
            other.id, at_round=9, superseded_by=None
        )

        assert closed is False
        assert (await MemoryRepository(session, theirs).get(other.id)) is not None


async def test_the_schema_refuses_validity_that_runs_backwards(db: Database) -> None:
    async with db.session() as session:
        with pytest.raises(IntegrityError):
            await session.execute(
                sql(
                    "INSERT INTO memories (id, run_id, agent_id, kind, text, importance, round,"
                    " valid_from, valid_to, dedupe_key) VALUES (:id, :run, 'a', 'observation',"
                    " 'x', 5, 2, 5, 2, 'k')"
                ),
                {"id": uuid4(), "run": RUN},
            )
        await session.rollback()


# ----------------------------------------------------------------- the columns


async def test_a_vector_round_trips_through_the_halfvec_column(db: Database) -> None:
    """Half precision is a storage decision, and a storage decision that cannot
    hold a vector is not one. 5.3 measures what it costs in recall."""
    async with db.session() as session:
        mine = scope("buyer_1")
        repo = MemoryRepository(session, mine)
        [stored] = await repo.add([memory(mine)])
        vector = [round(0.001 * index, 4) for index in range(384)]

        assert await repo.set_embeddings({stored.id: vector}, model="bge-small-en-v1.5") == 1
        await session.commit()

        read = (
            await session.execute(
                sql("SELECT embedding, embedding_model FROM memories WHERE id = :id"),
                {"id": stored.id},
            )
        ).one()
        assert read.embedding_model == "bge-small-en-v1.5"
        assert len(str(read.embedding).split(",")) == 384


async def test_a_vector_of_the_wrong_size_is_refused(db: Database) -> None:
    """The dimension is in the column type, so a model swap cannot half-happen."""
    async with db.session() as session:
        with pytest.raises(DBAPIError):
            await session.execute(
                sql("SELECT :v::halfvec(384)"), {"v": "[" + ",".join(["0"] * 10) + "]"}
            )
        await session.rollback()


async def test_the_search_column_is_maintained_by_the_database(db: Database) -> None:
    """Generated rather than written by the application: there is no code path
    that can forget to keep it in step."""
    async with db.session() as session:
        mine = scope("buyer_1")
        await MemoryRepository(session, mine).add(
            [memory(mine, "Beta Payroll discounted annual contracts.")]
        )
        await session.commit()

        found = (
            await session.execute(
                sql(
                    "SELECT text FROM memories WHERE run_id = :run AND agent_id = :agent"
                    " AND search @@ websearch_to_tsquery('english', 'discount')"
                ),
                {"run": mine.run_id, "agent": mine.agent_id},
            )
        ).all()

        assert len(found) == 1, "the stemmer matched 'discounted' from 'discount'"


async def test_text_longer_than_the_cap_is_refused_by_the_schema(db: Database) -> None:
    async with db.session() as session:
        with pytest.raises(IntegrityError):
            await session.execute(
                sql(
                    "INSERT INTO memories (id, run_id, agent_id, kind, text, importance, round,"
                    " valid_from, dedupe_key) VALUES (:id, :run, 'a', 'observation', :text, 5,"
                    " 2, 2, 'k')"
                ),
                {"id": uuid4(), "run": RUN, "text": "x" * 2001},
            )
        await session.rollback()


# ------------------------------------------------------------ beliefs and core


async def test_revising_a_belief_updates_it_rather_than_filing_a_second(
    db: Database,
) -> None:
    """Keyed on subject and predicate, which is what makes revision an update: a
    confidence that moves is the same belief, not a competing one."""
    async with db.session() as session:
        mine = scope("buyer_1")
        repo = MemoryRepository(session, mine)

        def claim(confidence: float, round_number: int) -> Belief:
            return Belief(
                id=uuid4(),
                run_id=mine.run_id,
                agent_id=mine.agent_id,
                subject="Beta Payroll",
                predicate="will_match",
                object="a price cut",
                confidence=confidence,
                updated_round=round_number,
            )

        await repo.upsert_belief(claim(0.4, 2))
        await repo.upsert_belief(claim(0.9, 5))
        await session.commit()

        [held] = await repo.beliefs()
        assert (held.confidence, held.updated_round) == (0.9, 5)


async def test_beliefs_are_scoped_like_everything_else(db: Database) -> None:
    async with db.session() as session:
        theirs = scope("rival_1")
        await MemoryRepository(session, theirs).upsert_belief(
            Belief(
                id=uuid4(),
                run_id=theirs.run_id,
                agent_id=theirs.agent_id,
                subject="s",
                predicate="p",
                object="o",
                confidence=0.5,
                updated_round=1,
            )
        )
        await session.commit()

        assert await MemoryRepository(session, scope("buyer_1")).beliefs() == []


async def test_core_memory_starts_empty_and_is_replaced_in_place(db: Database) -> None:
    """One editable block per agent: the agent rewrites it, so a second row would
    be a second source of truth for what it always knows."""
    async with db.session() as session:
        mine = scope("buyer_1")
        repo = MemoryRepository(session, mine)

        assert (await repo.core_memory()).block == ""
        await repo.write_core_memory("I am price-sensitive.", at_round=1)
        await repo.write_core_memory("I am price-sensitive and slow to switch.", at_round=4)
        await session.commit()

        block = await repo.core_memory()
        assert block.block == "I am price-sensitive and slow to switch."
        assert block.updated_round == 4
        rows = (
            await session.execute(
                sql("SELECT count(*) FROM agent_core_memory WHERE run_id = :run"),
                {"run": mine.run_id},
            )
        ).scalar_one()
        assert rows == 1


async def test_a_core_block_over_the_cap_is_refused_by_the_schema(db: Database) -> None:
    async with db.session() as session:
        with pytest.raises(IntegrityError):
            await session.execute(
                sql(
                    "INSERT INTO agent_core_memory (run_id, agent_id, block) VALUES"
                    " (:run, 'a', :block)"
                ),
                {"run": RUN, "block": "x" * 1001},
            )
        await session.rollback()


async def test_an_as_of_query_does_not_return_a_memory_recorded_later(
    db: Database,
) -> None:
    """The two clocks answer different questions, and both predicates are needed.

    A memory can be *about* an earlier span than the round it was written in —
    compaction produces exactly that, a summary recorded at round 20 with
    `valid_from = 1`. Filtering only on validity returns it from an as-of query
    about round 4, which is the agent holding something that did not exist yet.

    This was a real defect: `nearest(as_of_round=...)` filtered on `round` from
    6.1 onwards while `as_of()` did not, so two ways of asking the same question
    disagreed. It was found by a compaction measurement, not by either method's
    own tests.
    """
    scope = MemoryScope(run_id=uuid4(), agent_id="buyer_1")
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        await repository.add(
            [
                Memory(
                    id=uuid4(),
                    run_id=scope.run_id,
                    agent_id="buyer_1",
                    kind="observation",
                    text="Beta quoted 1,400 INR.",
                    importance=6,
                    round=2,
                    valid_from=2,
                    dedupe_key="observed-early",
                ),
                Memory(
                    id=uuid4(),
                    run_id=scope.run_id,
                    agent_id="buyer_1",
                    kind="summary",
                    text="Across rounds 1 to 6 Beta's quote fell from 1,400 INR.",
                    importance=6,
                    # Recorded late, describing an early span.
                    round=20,
                    valid_from=1,
                    dedupe_key="summary-late",
                ),
            ]
        )
        await session.commit()

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        at_four = await repository.as_of(4)
        at_twenty = await repository.as_of(20)

    assert [memory.kind for memory in at_four] == ["observation"], (
        "a summary written at round 20 was not available at round 4"
    )
    assert {memory.kind for memory in at_twenty} == {"observation", "summary"}
