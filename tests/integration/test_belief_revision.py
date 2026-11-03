"""Belief revision against real Postgres: upsert-in-place and the calibration.

The schema keys beliefs on `(run, agent, subject, predicate)` precisely so that
revision is an *update* to a held belief rather than a second opinion filed
beside the first (5.1). That only matters if it actually holds under the service,
which is what most of this checks — along with 7.4's calibration question: are
the beliefs an agent is most sure of the ones with the most behind them?
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.domain.memory import Belief, Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.memory.beliefs import NEUTRAL, calibration, held
from app.memory.contradiction import Verdict
from app.services.memory import MemoryService

from tests.unit.test_llm_router import build_router


class ConstantEmbedder:
    model = "test-model"

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vector = [0.05] * 384
        vector[0] = 1.0
        norm = sum(value * value for value in vector) ** 0.5
        return [[value / norm for value in vector] for _ in texts]


class ScriptedClassifier:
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
    router, _ = build_router({"gemini-3.5-flash-lite": []}, llm_mode="live")
    return MemoryService(db, LLMPipeline(router), embedder=ConstantEmbedder())


async def hold(
    db: Database,
    scope: MemoryScope,
    *,
    subject: str = "Beta Payroll",
    predicate: str = "will_hold",
    obj: str = "its price above 1,000 INR",
    confidence: float = 0.70,
) -> Belief:
    async with db.session() as session:
        stored = await MemoryRepository(session, scope).upsert_belief(
            Belief(
                id=uuid.uuid4(),
                run_id=scope.run_id,
                agent_id=scope.agent_id,
                subject=subject,
                predicate=predicate,
                object=obj,
                confidence=confidence,
                updated_round=2,
            )
        )
        await session.commit()
    return stored


async def observe(
    db: Database,
    scope: MemoryScope,
    text: str,
    *,
    round_number: int,
    actor: str = "seller_1",
    importance: int = 8,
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
                    provenance={"actor_id": actor},
                    valid_from=round_number,
                    dedupe_key=dedupe_key(scope.agent_id, (f"ev_r{round_number}",), text),
                )
            ]
        )
        await session.commit()
    return stored


# -------------------------------------------------------------- revision


async def test_contradicting_evidence_lowers_a_belief_in_place(db: Database) -> None:
    """Keyed on `(subject, predicate)`, so this is an update and not a second
    opinion filed beside the first."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    original = await hold(db, scope, confidence=0.70)
    evidence = await observe(db, scope, "Beta Payroll offered 900 INR per seat.", round_number=6)

    [change] = await service_for(db).revise_beliefs(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=6,
        evidence=[evidence],
        entities=("Beta Payroll",),
        trust={"seller_1": 1.0},
        classifier=ScriptedClassifier(
            Verdict(classification="contradicts", reason="the offer is below the threshold")
        ),
    )

    async with db.session() as session:
        beliefs = await MemoryRepository(session, scope).beliefs()

    assert len(beliefs) == 1, "revised in place, not duplicated"
    assert beliefs[0].confidence < original.confidence
    assert beliefs[0].evidence_memory_ids == (evidence.id,)
    assert change.event_type == "belief_changed"
    assert "below the threshold" in change.reason


async def test_two_pieces_of_evidence_compound_within_one_round(db: Database) -> None:
    """The second revision has to start from the first's result, or both revise
    from a stale value and the round's evidence is half-counted."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await hold(db, scope, confidence=0.80)
    first = await observe(db, scope, "Beta Payroll offered 900 INR.", round_number=6)
    second = await observe(db, scope, "Beta Payroll offered 880 INR.", round_number=6)

    changes = await service_for(db).revise_beliefs(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=6,
        evidence=[first, second],
        entities=("Beta Payroll",),
        trust={"seller_1": 1.0},
        classifier=ScriptedClassifier(
            Verdict(classification="contradicts", reason="below the threshold"),
            Verdict(classification="contradicts", reason="further below the threshold"),
        ),
    )

    assert len(changes) == 2
    assert changes[1].before == changes[0].after, "the second started where the first ended"
    async with db.session() as session:
        [belief] = await MemoryRepository(session, scope).beliefs()
    assert len(belief.evidence_memory_ids) == 2


async def test_an_unrelated_memory_leaves_the_belief_alone(db: Database) -> None:
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    original = await hold(db, scope, confidence=0.70)
    evidence = await observe(db, scope, "Beta Payroll hired a new sales lead.", round_number=6)

    changes = await service_for(db).revise_beliefs(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=6,
        evidence=[evidence],
        entities=("Beta Payroll",),
        classifier=ScriptedClassifier(
            Verdict(classification="unrelated", reason="a different property of the same actor")
        ),
    )

    assert changes == []
    async with db.session() as session:
        [belief] = await MemoryRepository(session, scope).beliefs()
    assert belief.confidence == original.confidence


async def test_a_belief_about_another_subject_never_reaches_the_classifier(
    db: Database,
) -> None:
    """The scoping, end to end: no model call for a belief the evidence cannot
    bear on."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await hold(db, scope, subject="Gamma HR", obj="its support response times")
    evidence = await observe(db, scope, "Beta Payroll offered 900 INR per seat.", round_number=6)
    classifier = ScriptedClassifier(
        Verdict(classification="contradicts", reason="should never be asked")
    )

    changes = await service_for(db).revise_beliefs(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=6,
        evidence=[evidence],
        entities=("Beta Payroll", "Gamma HR"),
        classifier=classifier,
    )

    assert classifier.asked == []
    assert changes == []


async def test_an_agent_with_no_beliefs_costs_no_model_calls(db: Database) -> None:
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    evidence = await observe(db, scope, "Beta Payroll offered 900 INR.", round_number=6)
    classifier = ScriptedClassifier()

    assert (
        await service_for(db).revise_beliefs(
            run_id=scope.run_id,
            agent_id="buyer_1",
            round_number=6,
            evidence=[evidence],
            classifier=classifier,
        )
        == []
    )
    assert classifier.asked == []


async def test_a_stance_flip_is_reported_distinctly(db: Database) -> None:
    """The timeline marks these differently: a conviction strengthening is a
    footnote, changing its mind is the story."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await hold(db, scope, confidence=NEUTRAL)
    evidence = await observe(db, scope, "Beta Payroll offered 900 INR.", round_number=6)

    [change] = await service_for(db).revise_beliefs(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=6,
        evidence=[evidence],
        entities=("Beta Payroll",),
        trust={"seller_1": 1.0},
        classifier=ScriptedClassifier(
            Verdict(classification="contradicts", reason="the price broke the threshold")
        ),
    )

    assert change.stance_flipped
    assert held(change.before) and not held(change.after)


async def test_an_untrusted_source_moves_nothing_and_writes_nothing(
    db: Database,
) -> None:
    """How much a claim should move a conviction depends on who said it — which
    is the opposite of what 6.3 found for *retrieval*, because relevance and
    credibility are not the same property."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    original = await hold(db, scope, confidence=0.70)
    evidence = await observe(
        db, scope, "Beta Payroll offered 900 INR.", round_number=6, actor="rumour_mill"
    )

    changes = await service_for(db).revise_beliefs(
        run_id=scope.run_id,
        agent_id="buyer_1",
        round_number=6,
        evidence=[evidence],
        entities=("Beta Payroll",),
        trust={"rumour_mill": 0.0},
        classifier=ScriptedClassifier(
            Verdict(classification="contradicts", reason="below the threshold")
        ),
    )

    assert changes == []
    async with db.session() as session:
        [belief] = await MemoryRepository(session, scope).beliefs()
    assert belief.confidence == original.confidence


# ------------------------------------------------------------- calibration


async def test_calibration_is_measured_over_a_revised_belief_set(
    db: Database, scorecard: dict[str, Any] | None = None
) -> None:
    """7.4's calibration check, run over beliefs the service actually revised
    rather than over hand-set numbers.

    Three beliefs are given the same starting confidence and then fed different
    amounts of supporting evidence, so if the revision rule works at all,
    confidence should end up ordered by evidence count — which is exactly what
    the coefficient measures.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    service = service_for(db)
    subjects = {"Beta Payroll": 1, "Gamma HR": 2, "Delta Books": 4}
    for subject in subjects:
        await hold(db, scope, subject=subject, obj=f"its position on {subject}")

    round_number = 5
    for subject, count in subjects.items():
        for _ in range(count):
            evidence = await observe(
                db,
                scope,
                f"{subject} confirmed its position again in round {round_number}.",
                round_number=round_number,
                # Modest evidence on purpose: importance 8 saturates a belief at
                # the 0.95 ceiling after two steps, and a measurement dominated
                # by the clamp would show tied confidences rather than the
                # ordering it is meant to check.
                importance=3,
            )
            await service.revise_beliefs(
                run_id=scope.run_id,
                agent_id="buyer_1",
                round_number=round_number,
                evidence=[evidence],
                entities=tuple(subjects),
                trust={"seller_1": 1.0},
                classifier=ScriptedClassifier(
                    Verdict(classification="supports", reason="the position was restated")
                ),
            )
            round_number += 1

    async with db.session() as session:
        beliefs = await MemoryRepository(session, scope).beliefs()
    coefficient, count = calibration(beliefs)

    if scorecard is not None:
        scorecard["belief calibration coefficient"] = coefficient
        scorecard["beliefs measured"] = count

    assert count == 3
    by_subject = {belief.subject: belief for belief in beliefs}
    assert (
        by_subject["Delta Books"].confidence
        > by_subject["Gamma HR"].confidence
        > by_subject["Beta Payroll"].confidence
    ), "more evidence produced more confidence"
    assert coefficient == pytest.approx(1.0), (
        "the agent is most sure of what it has most reason for"
    )


async def test_evidence_is_recorded_even_when_confidence_cannot_move(
    db: Database,
) -> None:
    """The flaw the calibration measurement exposed.

    A belief at the ceiling has nothing left to move, and the first version
    therefore discarded the evidence — so a belief with four supporting memories
    looked identical to one with two, and the calibration check, whose whole
    question is whether confidence is justified by evidence, could not see the
    difference. The evidence list is the record; confidence is a summary of it.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await hold(db, scope, confidence=0.95)
    service = service_for(db)

    for round_number in (6, 7, 8):
        evidence = await observe(
            db,
            scope,
            f"Beta Payroll restated its position in round {round_number}.",
            round_number=round_number,
        )
        changes = await service.revise_beliefs(
            run_id=scope.run_id,
            agent_id="buyer_1",
            round_number=round_number,
            evidence=[evidence],
            entities=("Beta Payroll",),
            trust={"seller_1": 1.0},
            classifier=ScriptedClassifier(
                Verdict(classification="supports", reason="the position was restated")
            ),
        )
        assert changes == [], "nothing moved, so nothing is on the timeline"

    async with db.session() as session:
        [belief] = await MemoryRepository(session, scope).beliefs()

    assert belief.confidence == pytest.approx(0.95), "already at the ceiling"
    assert len(belief.evidence_memory_ids) == 3, "and all three memories are on record"
