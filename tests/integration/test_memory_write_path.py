"""The write path against real Postgres, where the constraints are real.

The unit tests use a double that enforces the dedupe key because the property
depends on it. These check the same properties where the arbiter is the database:
replaying a round collides on a unique index rather than on a dict, a closure is
a real UPDATE that `as_of` can still see around, and the namespace isolation is
the repository's rather than a test fake's.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID, uuid4

import pytest
from app.core.config import Settings
from app.domain.events import Event
from app.domain.memory import Memory, MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.memory.write import (
    Embedder,
    MemoryStore,
    MemoryWriter,
    Reconciler,
    Reconciliation,
    Scored,
    WriteResult,
)
from sqlalchemy.ext.asyncio import AsyncSession

ROSTER = {
    "buyer_1": "smb_buyer",
    "buyer_2": "smb_buyer",
    "seller_1": "incumbent",
}


class FlatScorer:
    """Scores without a model: this suite is about storage, not judgement."""

    async def score(self, archetype: str, observations: Sequence[str]) -> list[Scored]:
        return [
            Scored(score=6, reason=f"relevant to a {archetype} for its margins")
            for _ in observations
        ]


class SequenceEmbedder:
    """Deterministic vectors that are **close together**, which is the point.

    The writer only consults a reconciler when a neighbour is within
    `RECONCILE_DISTANCE` — there is nothing to reconcile against otherwise, and
    asking anyway would be a model call per observation for an answer the
    geometry already gave. So a double that returned near-orthogonal vectors
    would make every reconciliation test short-circuit to ADD and pass while
    exercising none of the code it names. These sit about 5e-5 apart.

    Distinct rather than identical, so the neighbour ordering is a ranking rather
    than a tie being broken arbitrarily.
    """

    model = "test-model"

    def __init__(self) -> None:
        self._seen: dict[str, int] = {}

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            index = self._seen.setdefault(text, len(self._seen))
            vector = [1.0] * 384
            vector[index % 384] += 0.15
            norm = sum(value * value for value in vector) ** 0.5
            vectors.append([value / norm for value in vector])
        return vectors


class ScriptedReconciler:
    def __init__(self, *decisions: Reconciliation) -> None:
        self._decisions = list(decisions)

    async def decide(
        self, candidate: str, neighbours: Sequence[tuple[Memory, float]]
    ) -> Reconciliation:
        if self._decisions:
            return self._decisions.pop(0)
        return Reconciliation(decision="ADD", reason="nothing comparable is held")


def event(**overrides: object) -> Event:
    return Event.model_validate(
        {
            "id": "ev_1",
            "round": 3,
            "actor_id": "seller_1",
            "summary": "Beta Payroll cut its price to 1,100 INR per seat.",
            **overrides,
        }
    )


@pytest.fixture
async def db(database: Settings) -> Database:
    return Database(database.database_url, pool_size=2, max_overflow=0)


def writer_over(
    session: AsyncSession, *, reconciler: Reconciler | None = None, embedder: Embedder | None = None
) -> MemoryWriter:
    def store_for(scope: MemoryScope) -> MemoryStore:
        return MemoryRepository(session, scope)

    return MemoryWriter(
        store_for,
        embedder=embedder or SequenceEmbedder(),
        scorer=FlatScorer(),
        reconciler=reconciler,
    )


async def write(
    db: Database,
    *,
    run_id: UUID,
    round_number: int,
    events: Sequence[Event],
    reconciler: Reconciler | None = None,
    embedder: Embedder | None = None,
) -> WriteResult:
    """One round, one transaction — the boundary the service owns in production."""
    async with db.session() as session:
        result = await writer_over(session, reconciler=reconciler, embedder=embedder).write_round(
            run_id=run_id, round_number=round_number, events=events, roster=ROSTER
        )
        await session.commit()
    return result


async def test_replaying_a_whole_round_creates_zero_duplicate_memories(db: Database) -> None:
    """Phase 5's exit criterion, with the unique index as the arbiter rather than
    a check-then-insert that two workers could both pass."""
    run_id = uuid4()
    embedder = SequenceEmbedder()
    events = [event(visibility="public"), event(id="ev_2", visibility="private")]

    first = await write(db, run_id=run_id, round_number=3, events=events, embedder=embedder)
    second = await write(db, run_id=run_id, round_number=3, events=events, embedder=embedder)

    assert first.written == 4
    assert second.written == 0
    assert second.skipped_duplicate == 4

    async with db.session() as session:
        total = 0
        for agent_id in ROSTER:
            repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id=agent_id))
            total += await repository.count()
    assert total == 4, "three agents saw the public event; only the actor saw its own"


async def test_an_update_closes_the_old_memory_without_losing_the_past(db: Database) -> None:
    """The reason revision closes rather than deletes: round 3's answer has to
    survive round 4 correcting it."""
    run_id = uuid4()
    embedder = SequenceEmbedder()
    scope = MemoryScope(run_id=run_id, agent_id="seller_1")
    await write(
        db, run_id=run_id, round_number=3, events=[event(visibility="private")], embedder=embedder
    )

    async with db.session() as session:
        [held] = await MemoryRepository(session, scope).open_memories()

    await write(
        db,
        run_id=run_id,
        round_number=4,
        events=[event(id="ev_2", visibility="private", summary="Beta cut its price to 900 INR.")],
        reconciler=ScriptedReconciler(
            Reconciliation(decision="UPDATE", reason="the price moved to 900", target_id=held.id)
        ),
        embedder=embedder,
    )

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        open_now = await repository.open_memories()
        as_of_three = await repository.as_of(3)
        replaced = await repository.get(held.id)
        links = await repository.links_from(open_now[0].id)

    assert [memory.text for memory in open_now] == ["I did this: Beta cut its price to 900 INR."]
    assert replaced is not None and replaced.valid_to == 4
    assert replaced.superseded_by == open_now[0].id
    assert held.id in {memory.id for memory in as_of_three}, "round 3 is still answerable"
    assert [link.kind for link in links] == ["merged_into"]
    assert "price moved" in links[0].reason, "the reason is stored, not just the decision"


async def test_a_private_event_reaches_exactly_one_agents_store(db: Database) -> None:
    """The leakage property at the level that matters: not "the query filters"
    but "the row was never written for anyone else"."""
    run_id = uuid4()
    await write(db, run_id=run_id, round_number=3, events=[event(visibility="private")])

    async with db.session() as session:
        counts = {}
        for agent_id in ROSTER:
            repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id=agent_id))
            counts[agent_id] = await repository.count()

    assert counts == {"seller_1": 1, "buyer_1": 0, "buyer_2": 0}


async def test_a_dm_reaches_the_sender_and_the_named_recipient_only(db: Database) -> None:
    run_id = uuid4()
    await write(
        db,
        run_id=run_id,
        round_number=3,
        events=[event(visibility="dm", recipients=("buyer_1",))],
    )

    async with db.session() as session:
        stored = {}
        for agent_id in ROSTER:
            repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id=agent_id))
            stored[agent_id] = [memory.text for memory in await repository.open_memories()]

    assert stored["buyer_2"] == []
    assert stored["buyer_1"] == ["Privately: Beta Payroll cut its price to 1,100 INR per seat."]
    assert stored["seller_1"][0].startswith("Privately: I did this:")


async def test_memories_are_written_with_their_embeddings_attached(db: Database) -> None:
    """Otherwise the next round's reconciliation has nothing to find neighbours
    with, and every observation looks new."""
    run_id = uuid4()
    await write(db, run_id=run_id, round_number=3, events=[event(visibility="public")])

    async with db.session() as session:
        repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id="buyer_1"))
        [memory] = await repository.open_memories()
        [query] = await SequenceEmbedder().embed(["anything"])
        found = await repository.nearest(query, limit=5)

    assert memory.embedding_model == "test-model"
    assert [m.id for m, _ in found] == [memory.id], "and the vector is searchable"


async def test_provenance_records_why_each_memory_exists(db: Database) -> None:
    """What the decision inspector reads. A memory whose weight and survival
    cannot be explained is one a human cannot audit."""
    run_id = uuid4()
    await write(db, run_id=run_id, round_number=3, events=[event(visibility="public")])

    async with db.session() as session:
        repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id="buyer_1"))
        [memory] = await repository.open_memories()

    assert memory.source_event_ids == ("ev_1",)
    assert memory.provenance["decision"] == "ADD"
    assert memory.provenance["actor_id"] == "seller_1"
    assert memory.provenance["visibility"] == "public"
    assert "smb_buyer" in str(memory.provenance["importance_reason"])


async def test_a_failed_round_writes_nothing_at_all(db: Database) -> None:
    """One transaction per round. A half-written round would leave an agent
    holding a correction without the thing it corrected."""
    run_id = uuid4()

    class Exploding:
        async def decide(self, candidate: str, neighbours: object) -> Reconciliation:
            raise RuntimeError("reconciliation failed mid-round")

    await write(db, run_id=run_id, round_number=3, events=[event(visibility="public")])
    with pytest.raises(RuntimeError, match="mid-round"):
        await write(
            db,
            run_id=run_id,
            round_number=4,
            events=[event(id="ev_2", visibility="public", summary="Beta raised its price.")],
            reconciler=Exploding(),
        )

    async with db.session() as session:
        repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id="buyer_1"))
        assert await repository.count() == 1, "round 4 left no trace"


# ------------------------------------------------- the service, wiring included


async def test_the_service_writes_a_round_through_the_real_pipeline(db: Database) -> None:
    """`MemoryService` is thin, but it owns the transaction boundary and decides
    what gets handed to whom — including that no embedder means no reconciler.
    Left unexercised, the one component that can half-write a round would have no
    test at all.
    """
    import json

    from app.agents.middleware import LLMPipeline
    from app.services.memory import MemoryService
    from langchain_core.messages import AIMessage

    from tests.unit.test_llm_router import build_router

    def scored(count: int) -> AIMessage:
        return AIMessage(
            content=json.dumps(
                {
                    "scores": [
                        {"score": 7, "reason": "this moves what the actor is willing to pay"}
                        for _ in range(count)
                    ]
                }
            )
        )

    # Two archetypes see this round, so two scoring calls and no reconciliation:
    # round one holds nothing to reconcile against.
    router, _ = build_router({"gemini-3.5-flash-lite": [scored(1), scored(1)]}, llm_mode="live")
    service = MemoryService(db, LLMPipeline(router), embedder=SequenceEmbedder())
    run_id = uuid4()

    result = await service.write_round(
        run_id=run_id, round_number=3, events=[event(visibility="public")], roster=dict(ROSTER)
    )

    assert result.written == 3
    assert result.scored_calls == 2, "one per archetype, which is the exit criterion"
    async with db.session() as session:
        repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id="buyer_1"))
        [memory] = await repository.open_memories()
    assert memory.importance == 7, "the model's score reached the row"
    assert "willing to pay" in str(memory.provenance["importance_reason"])


async def test_the_service_without_an_embedder_stores_without_reconciling(db: Database) -> None:
    """Degraded rather than refusing: a machine with no model cached still runs a
    simulation, with noisier memory and nothing silently dropped."""
    from app.agents.middleware import LLMPipeline
    from app.services.memory import MemoryService
    from langchain_core.messages import AIMessage

    from tests.unit.test_llm_router import build_router

    router, _ = build_router(
        {"gemini-3.5-flash-lite": [AIMessage(content="not json")]}, llm_mode="live"
    )
    service = MemoryService(db, LLMPipeline(router), embedder=None)
    run_id = uuid4()

    result = await service.write_round(
        run_id=run_id, round_number=3, events=[event(visibility="public")], roster=dict(ROSTER)
    )

    assert result.written == 3, "stored at heuristic weights rather than not stored"
    assert result.decisions == {"ADD": 3}
    async with db.session() as session:
        repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id="buyer_1"))
        [memory] = await repository.open_memories()
    assert memory.embedding_model is None


# ------------------------------------------------- the harness, in miniature


async def test_several_rounds_leave_every_agent_holding_only_its_own(db: Database) -> None:
    """What `make load-test` checks at 50k, small enough to run in the gate.

    Shares the harness's event generator rather than defining a second corpus, so
    the thing the gate protects is the thing the harness measures. Four rounds of
    a mixed-visibility feed, then: every agent sees only its own rows, no agent
    can fetch another's by primary key, and replaying every round writes nothing.
    """
    from scripts.synthetic import events_for_round, roster

    run_id = uuid4()
    people = roster(4)
    embedder = SequenceEmbedder()
    rounds = range(1, 5)

    async def run_rounds() -> list[int]:
        written = []
        for round_number in rounds:
            events = events_for_round(round_number, count=6, agents=list(people))
            async with db.session() as session:

                def store_for(scope: MemoryScope, bound: object = session) -> MemoryStore:
                    return MemoryRepository(bound, scope)  # type: ignore[arg-type]

                result = await MemoryWriter(
                    store_for, embedder=embedder, scorer=FlatScorer(), reconciler=None
                ).write_round(
                    run_id=run_id,
                    round_number=round_number,
                    events=events,
                    roster=people,
                )
                await session.commit()
            written.append(result.written)
        return written

    first = await run_rounds()
    assert sum(first) > 0, "the generator produced a feed somebody could see"

    async with db.session() as session:
        owned = {}
        for agent_id in people:
            repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id=agent_id))
            rows = await repository.as_of(max(rounds), limit=10_000)
            assert all(memory.agent_id == agent_id for memory in rows)
            owned[agent_id] = [memory.id for memory in rows]

        for agent_id in people:
            repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id=agent_id))
            for other, ids in owned.items():
                if other != agent_id and ids:
                    assert await repository.get(ids[0]) is None, (
                        f"{agent_id} read {other}'s memory by primary key"
                    )

    assert await run_rounds() == [0 for _ in rounds], "a full replay writes nothing"
