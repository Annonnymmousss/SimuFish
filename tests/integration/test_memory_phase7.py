"""Phase 7 exit proofs: durable belief history and quality after compaction."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.agents.middleware import LLMPipeline
from app.domain.memory import MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.memory.contradiction import Verdict
from app.services.memory import MemoryService

from tests.evals.retrieval_metrics import precision_at_k
from tests.integration.test_belief_revision import ScriptedClassifier, hold, observe, service_for
from tests.integration.test_consolidation import seed, summary_reply, unit
from tests.unit.test_llm_router import build_router


@pytest.fixture
async def db(database):
    handle = Database(database.database_url)
    yield handle
    await handle.dispose()


def contradiction():
    return ScriptedClassifier(
        Verdict(classification="contradicts", reason="the price fell below the belief's threshold")
    )


async def test_contradiction_flips_belief_and_persists_event_with_source_links(db):
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    original = await hold(db, scope, confidence=0.70)
    worker = service_for(db)
    for round_number in [6, 7]:
        evidence = await observe(
            db, scope, f"Beta Payroll offered {900 - round_number} INR.", round_number=round_number
        )
        await worker.revise_beliefs(
            run_id=scope.run_id,
            agent_id=scope.agent_id,
            round_number=round_number,
            evidence=[evidence],
            trust={"seller_1": 1.0},
            classifier=contradiction(),
        )
    # A new repository (as a process restart would create) reads a durable history.
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        events = await repository.belief_events(as_of_round=7)
        [current] = await repository.beliefs()
        assert len(events) == 2
        assert events[0].payload["before"] == original.confidence
        assert events[0].payload["after"] == events[1].payload["before"]
        assert events[0].payload["previous_event_id"] is None
        assert events[1].payload["previous_event_id"] == events[0].id
        assert events[1].payload["after"] == current.confidence
        assert events[1].payload["stance_flipped"]
        for event in events:
            assert event.visibility == "private" and event.payload["event_type"] == "belief_changed"
            assert event.payload["belief_id"] == str(original.id)
            source = await repository.get(uuid.UUID(event.payload["evidence_memory_id"]))
            assert source is not None and source.source_event_ids
        assert len(await repository.belief_events(as_of_round=6)) == 1
        assert (
            await MemoryRepository(
                session, MemoryScope(run_id=scope.run_id, agent_id="seller_1")
            ).belief_events(as_of_round=7)
            == []
        )
        assert (
            await MemoryRepository(
                session, MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
            ).belief_events(as_of_round=7)
            == []
        )


async def test_duplicate_concurrent_evidence_moves_belief_and_emits_event_once(db):
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await hold(db, scope, confidence=0.70)
    evidence = await observe(db, scope, "Beta Payroll offered 900 INR.", round_number=6)

    async def revise():
        return await service_for(db).revise_beliefs(
            run_id=scope.run_id,
            agent_id=scope.agent_id,
            round_number=6,
            evidence=[evidence],
            trust={"seller_1": 1.0},
            classifier=contradiction(),
        )

    results = await asyncio.gather(revise(), revise())
    assert sum(map(len, results)) == 1
    assert await revise() == []
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        [belief] = await repository.beliefs()
        assert belief.evidence_memory_ids == (evidence.id,)
        assert len(await repository.belief_events(as_of_round=6)) == 1


async def test_same_round_event_links_preserve_revision_order(db):
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await hold(db, scope, confidence=0.70)
    first = await observe(db, scope, "Beta Payroll offered 900 INR.", round_number=6)
    second = await observe(db, scope, "Beta Payroll offered 850 INR.", round_number=6)
    classifier = ScriptedClassifier(
        *[Verdict(classification="contradicts", reason="below the threshold") for _ in range(2)]
    )
    changes = await service_for(db).revise_beliefs(
        run_id=scope.run_id,
        agent_id=scope.agent_id,
        round_number=6,
        evidence=[first, second],
        trust={"seller_1": 1.0},
        classifier=classifier,
    )
    assert len(changes) == 2
    async with db.session() as session:
        events = await MemoryRepository(session, scope).belief_events(as_of_round=6)
    assert events[0].payload["evidence_memory_id"] == str(first.id)
    assert events[1].payload["evidence_memory_id"] == str(second.id)
    assert events[1].payload["previous_event_id"] == events[0].id
    assert events[1].payload["before"] == events[0].payload["after"]


async def test_belief_update_rolls_back_if_event_cannot_be_recorded(db, monkeypatch):
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    original = await hold(db, scope)
    evidence = await observe(db, scope, "Beta Payroll offered 900 INR.", round_number=6)

    async def fail(*args):
        raise RuntimeError("event store unavailable")

    monkeypatch.setattr(MemoryRepository, "record_belief_event", fail)
    with pytest.raises(RuntimeError, match="event store unavailable"):
        await service_for(db).revise_beliefs(
            run_id=scope.run_id,
            agent_id=scope.agent_id,
            round_number=6,
            evidence=[evidence],
            classifier=contradiction(),
        )
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        [current] = await repository.beliefs()
        assert current == original
        assert await repository.belief_events(as_of_round=6) == []


@pytest.mark.parametrize("invalid", ["other_agent", "future", "forged"])
async def test_belief_revision_rejects_foreign_future_or_forged_evidence(db, invalid):
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await hold(db, scope)
    owner = (
        scope if invalid != "other_agent" else MemoryScope(run_id=scope.run_id, agent_id="seller_1")
    )
    evidence = await observe(
        db, owner, "Beta Payroll offered 900 INR.", round_number=9 if invalid == "future" else 6
    )
    if invalid == "forged":
        evidence = evidence.model_copy(update={"text": "Beta Payroll offered 10 INR."})
    judge = contradiction()
    with pytest.raises(ValueError, match="evidence"):
        await service_for(db).revise_beliefs(
            run_id=scope.run_id,
            agent_id=scope.agent_id,
            round_number=6,
            evidence=[evidence],
            classifier=judge,
        )
    assert judge.asked == []


async def test_consolidation_reduces_27_memories_to_9_without_precision_regression(db):
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    corpus = []
    for index in range(20):
        corpus.append(
            (
                f"Round {index + 1}: Beta Payroll quoted {1400 - index * 20} INR.",
                index + 1,
                6,
                unit(index),
            )
        )
        if index % 3 == 0:
            corpus.append(
                (
                    f"Round {index + 1}: Beta quoted {1400 - index * 20} INR a seat.",
                    index + 1,
                    4,
                    unit(index, jitter=0.02),
                )
            )
    await seed(db, scope, corpus)
    probes = [(f"{1400 - index * 20} INR", unit(index)) for index in [0, 11, 12, 15, 19]]

    async def measure():
        scores = []
        async with db.session() as session:
            repository = MemoryRepository(session, scope)
            held = await repository.as_of(20, limit=100)
            for fact, query in probes:
                # Relabel replacements only when their actual text retains the
                # queried fact. Provenance alone cannot excuse a lossy summary.
                gold = {str(memory.id): 1 for memory in held if fact in memory.text}
                assert gold, f"consolidation lost the labelled fact {fact}"
                hits = await repository.nearest(query, limit=5, as_of_round=20)
                scores.append(precision_at_k([str(memory.id) for memory, _ in hits], gold))
            return len(held), scores

    before, before_scores = await measure()

    class SummaryEmbedder:
        model = "test-model"

        async def embed(self, texts):
            combined = [first + second for first, second in zip(unit(0), unit(11), strict=True)]
            norm = sum(value * value for value in combined) ** 0.5
            return [[value / norm for value in combined] for _ in texts]

    router, _ = build_router(
        {
            "gemini-3.5-flash-lite": [
                summary_reply(
                    "Between rounds 1 and 12 Beta Payroll's quote fell from 1400 INR to 1180 INR.",
                    ["1400", "1180"],
                )
            ]
        },
        llm_mode="live",
    )
    await MemoryService(db, LLMPipeline(router), embedder=SummaryEmbedder()).consolidate(
        run_id=scope.run_id,
        agent_id=scope.agent_id,
        archetype="smb_buyer",
        round_number=20,
        window=8,
    )
    after, after_scores = await measure()
    assert (before, after) == (27, 9)
    assert all(after >= before for before, after in zip(before_scores, after_scores, strict=True))
    assert sum(before_scores) / 5 == sum(after_scores) / 5 == 1.0
