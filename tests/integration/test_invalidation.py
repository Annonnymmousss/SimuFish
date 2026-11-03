"""Bi-temporal invalidation: the exit criterion, and what it costs to get wrong.

Phase 7's criterion is that as-of queries are correct at three different rounds
for a twice-changed fact. That is the whole justification for giving memories two
clocks in 5.1 — a question about round 3 must be answered with round 3's belief,
not round 12's — so it is measured here rather than argued.

The other half is the asymmetry. A missed contradiction leaves an agent holding
two versions of a fact, which retrieval surfaces together and a later round can
sort out. A *wrong* contradiction retires a memory that was still true, and
nothing downstream notices. Several tests below are about the second case.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import pytest
from app.core.config import Settings
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.memory.contradiction import Verdict
from app.services.memory import MemoryService


def unit(index: int, *, dimensions: int = 384) -> list[float]:
    """Close together on purpose: these memories are all about one subject, so
    the distance filter must not be what separates them."""
    vector = [0.05] * dimensions
    vector[index % dimensions] = 1.0
    norm = sum(value * value for value in vector) ** 0.5
    return [value / norm for value in vector]


class ConstantEmbedder:
    model = "test-model"

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        # Every memory in these tests is about Beta's price, so they all sit in
        # the same place: the subject filter and the classifier do the work.
        return [unit(0) for _ in texts]


class ScriptedClassifier:
    """Answers from a script, so the test controls the judgement."""

    def __init__(self, *verdicts: Verdict) -> None:
        self._verdicts = list(verdicts)
        self.asked: list[tuple[str, str]] = []

    async def classify(self, candidate: str, incoming: str) -> Verdict:
        self.asked.append((candidate, incoming))
        if self._verdicts:
            return self._verdicts.pop(0)
        return Verdict(classification="unrelated", reason="nothing scripted for this pair")


@pytest.fixture
async def db(database: Settings) -> Database:
    return Database(database.database_url, pool_size=4, max_overflow=0)


def service_for(db: Database) -> MemoryService:
    from app.agents.middleware import LLMPipeline

    from tests.unit.test_llm_router import build_router

    router, _ = build_router({"gemini-3.5-flash-lite": []}, llm_mode="live")
    return MemoryService(db, LLMPipeline(router), embedder=ConstantEmbedder())


async def write(
    db: Database, scope: MemoryScope, text: str, *, round_number: int, importance: int = 7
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
                    importance=importance,
                    round=round_number,
                    source_event_ids=(f"ev_r{round_number}",),
                    valid_from=round_number,
                    dedupe_key=dedupe_key(scope.agent_id, (f"ev_r{round_number}",), text),
                )
            ]
        )
        await repository.set_embeddings({stored.id: unit(0)}, model="test-model")
        await session.commit()
    return stored


# ---------------------------------------------------- the exit criterion


async def test_as_of_queries_are_correct_at_three_rounds_for_a_twice_changed_fact(
    db: Database,
) -> None:
    """Phase 7's exit criterion, and the reason memories have two clocks.

    A price is quoted in round 2, changes in round 6, and changes again in round
    10. Asked at rounds 3, 7 and 12, the store must return the then-current
    figure each time — not the latest one, and not all three.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    service = service_for(db)

    first = await write(db, scope, "Beta Payroll charges 1,400 INR per seat.", round_number=2)
    assert first

    second = await write(db, scope, "Beta Payroll charges 1,100 INR per seat.", round_number=6)
    retired_first = await service.invalidate_contradicted(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=6,
        incoming=[second],
        entities=("Beta Payroll",),
        classifier=ScriptedClassifier(
            Verdict(classification="contradicts", reason="the per-seat price moved to 1,100")
        ),
    )

    third = await write(db, scope, "Beta Payroll charges 900 INR per seat.", round_number=10)
    retired_second = await service.invalidate_contradicted(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=10,
        incoming=[third],
        entities=("Beta Payroll",),
        classifier=ScriptedClassifier(
            Verdict(classification="contradicts", reason="the per-seat price moved to 900")
        ),
    )

    assert len(retired_first) == 1 and len(retired_second) == 1

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        at_three = await repository.as_of(3)
        at_seven = await repository.as_of(7)
        at_twelve = await repository.as_of(12)
        total = await repository.count()

    assert [memory.text for memory in at_three] == ["Beta Payroll charges 1,400 INR per seat."], (
        "round 3 is answered with round 3's belief"
    )
    assert [memory.text for memory in at_seven] == ["Beta Payroll charges 1,100 INR per seat."], (
        "and round 7 with round 7's"
    )
    assert [memory.text for memory in at_twelve] == ["Beta Payroll charges 900 INR per seat."], (
        "and round 12 with the current one"
    )
    assert total == 3, "all three rows are still on disk"


async def test_the_whole_history_is_reconstructable_from_the_links(
    db: Database,
) -> None:
    """The other half of the exit criterion: a contradiction has to leave a
    trail, so a report can defend "this agent's belief changed at round 6"."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    service = service_for(db)
    first = await write(db, scope, "Beta Payroll charges 1,400 INR per seat.", round_number=2)
    second = await write(db, scope, "Beta Payroll charges 900 INR per seat.", round_number=6)

    [invalidation] = await service.invalidate_contradicted(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=6,
        incoming=[second],
        entities=("Beta Payroll",),
        classifier=ScriptedClassifier(
            Verdict(classification="contradicts", reason="the per-seat price moved to 900")
        ),
    )

    assert invalidation.event_type == "fact_invalidated"
    assert invalidation.retired_id == first.id
    assert invalidation.successor_id == second.id
    assert "900" in invalidation.reason

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        links = await repository.links_from(second.id)
        retired = await repository.get(first.id)

    assert [link.kind for link in links] == ["contradicts"]
    assert links[0].target_id == first.id
    assert "moved to 900" in links[0].reason, "the reason is stored, not just the fact"
    assert retired is not None
    assert retired.valid_to == 6 and retired.superseded_by == second.id


# -------------------------------------------- what must *not* be invalidated


async def test_a_supporting_memory_retires_nothing(db: Database) -> None:
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    service = service_for(db)
    await write(db, scope, "Beta Payroll charges 900 INR per seat.", round_number=2)
    again = await write(
        db, scope, "Beta Payroll confirmed 900 INR per seat in writing.", round_number=4
    )

    invalidations = await service.invalidate_contradicted(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=4,
        incoming=[again],
        entities=("Beta Payroll",),
        classifier=ScriptedClassifier(
            Verdict(classification="supports", reason="the same figure, confirmed")
        ),
    )

    assert invalidations == []
    async with db.session() as session:
        assert len(await MemoryRepository(session, scope).open_memories()) == 2


async def test_a_memory_about_another_subject_never_reaches_the_classifier(
    db: Database,
) -> None:
    """The scoping, end to end: no model call is made at all, which is the saving
    and also the safety — a model asked about two near-identical sentences will
    sometimes say they conflict."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    service = service_for(db)
    await write(db, scope, "Beta Payroll charges 900 INR per seat.", round_number=2)
    other = await write(db, scope, "Gamma HR charges 900 INR per seat.", round_number=4)
    classifier = ScriptedClassifier(
        Verdict(classification="contradicts", reason="this should never be asked")
    )

    invalidations = await service.invalidate_contradicted(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=4,
        incoming=[other],
        entities=("Beta Payroll", "Gamma HR"),
        classifier=classifier,
    )

    assert classifier.asked == [], "different subjects, so nothing was asked"
    assert invalidations == []


async def test_one_incoming_memory_retires_at_most_one_fact(db: Database) -> None:
    """A new fact replaces the one claim it supersedes. Retiring several at once
    is how a single mis-classification empties an agent's memory of a subject."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    service = service_for(db)
    await write(db, scope, "Beta Payroll charges 1,400 INR per seat.", round_number=2)
    await write(db, scope, "Beta Payroll charges 1,200 INR per seat.", round_number=3)
    latest = await write(db, scope, "Beta Payroll charges 900 INR per seat.", round_number=6)

    invalidations = await service.invalidate_contradicted(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=6,
        incoming=[latest],
        entities=("Beta Payroll",),
        classifier=ScriptedClassifier(
            Verdict(classification="contradicts", reason="the price moved to 900"),
            Verdict(classification="contradicts", reason="the price moved to 900"),
        ),
    )

    assert len(invalidations) == 1
    async with db.session() as session:
        open_now = await MemoryRepository(session, scope).open_memories()
    assert len(open_now) == 2, "one retired, and the other left for a later round"


async def test_another_agents_fact_is_never_invalidated(db: Database) -> None:
    """Invalidation runs inside one namespace, like everything since 5.1."""
    run_id = uuid.uuid4()
    mine = MemoryScope(run_id=run_id, agent_id="buyer_1")
    theirs = MemoryScope(run_id=run_id, agent_id="seller_1")
    await write(db, theirs, "Beta Payroll charges 1,400 INR per seat.", round_number=2)
    mine_memory = await write(db, mine, "Beta Payroll charges 900 INR per seat.", round_number=6)
    classifier = ScriptedClassifier(
        Verdict(classification="contradicts", reason="should never be asked")
    )

    invalidations = await service_for(db).invalidate_contradicted(
        run_id=run_id,
        agent_id="buyer_1",
        round_number=6,
        incoming=[mine_memory],
        entities=("Beta Payroll",),
        classifier=classifier,
    )

    assert invalidations == []
    assert classifier.asked == []
    async with db.session() as session:
        held = await MemoryRepository(session, theirs).open_memories()
    assert len(held) == 1, "the other agent's memory is untouched"


async def test_nothing_happens_without_an_embedder(db: Database) -> None:
    """No vectors, no neighbours, nothing to contradict. Degraded, not broken —
    the same contract as reconciliation in 5.4."""
    from app.agents.middleware import LLMPipeline

    from tests.unit.test_llm_router import build_router

    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    memory = await write(db, scope, "Beta Payroll charges 900 INR.", round_number=2)
    router, _ = build_router({"gemini-3.5-flash-lite": []}, llm_mode="live")
    service = MemoryService(db, LLMPipeline(router), embedder=None)

    assert (
        await service.invalidate_contradicted(
            run_id=scope.run_id, agent_id="buyer_1", round_number=3, incoming=[memory]
        )
        == []
    )
