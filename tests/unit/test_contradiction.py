"""Contradiction scoping: which pairs are worth asking a model about.

The roadmap's pitfall is running contradiction detection on everything, and the
cost is not only tokens. A model asked whether two unrelated sentences
contradict will sometimes say yes, and a wrong contradiction **retires a memory
that was still true** — after which the agent simply stops knowing something and
nothing downstream notices. So the filters matter more than the classifier.
"""

from __future__ import annotations

import uuid

import pytest
from app.domain.memory import Memory
from app.memory.contradiction import (
    CONTRADICTION_DISTANCE,
    MAX_CANDIDATES,
    candidates_for_contradiction,
    shares_subject,
)

ENTITIES = ("Beta Payroll", "Gamma HR", "buyer_2")


def memory(text: str, *, kind: str = "observation", round_number: int = 3) -> Memory:
    return Memory(
        id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        agent_id="buyer_1",
        kind=kind,
        text=text,
        importance=6,
        round=round_number,
        valid_from=round_number,
        dedupe_key=f"key-{uuid.uuid4().hex[:10]}",
    )


# ------------------------------------------------------------ subject scoping


def test_two_statements_about_one_entity_share_a_subject() -> None:
    assert shares_subject(
        "Beta Payroll now charges 900 INR.", "Beta Payroll charges 1,100 INR.", ENTITIES
    )


def test_two_statements_about_different_entities_do_not() -> None:
    """The case a similarity threshold gets wrong: these are highly similar and
    must never be compared, because neither invalidates the other."""
    assert not shares_subject(
        "Beta Payroll charges 900 INR.", "Gamma HR charges 900 INR.", ENTITIES
    )


def test_a_shared_number_is_not_a_shared_subject() -> None:
    """The bug this function was written with, and the test caught.

    6.5's extractor keeps any digit-bearing token, because `PR-4410` and `900`
    are both worth giving a keyword search. For subject scoping they are not
    alike: a code names a thing, while a bare number is a *value* that two
    statements about entirely different subjects can share — and that pair is the
    most dangerous one to send to a model, because the sentences are
    near-identical and it will often say they conflict.

    Stated with the entity list supplied, which is how every real caller works:
    the names are what carry the subject, and the shared `900` must not override
    them.
    """
    assert not shares_subject(
        "Beta Payroll charges 900 INR.", "Gamma HR charges 900 INR.", ENTITIES
    )
    assert shares_subject(
        "Beta Payroll charges 900 INR.", "Beta Payroll charges 1,100 INR.", ENTITIES
    )


def test_with_no_entity_list_there_is_nothing_to_scope_on() -> None:
    """The documented fallback, stated so it is a decision rather than a surprise.

    Without canonical names, a short sentence of common words yields no subject
    at all — and the function then allows the comparison rather than silently
    exempting the pair from invalidation. The cost is a model call that answers
    `unrelated`; the alternative is a class of memory that can never be
    contradicted.
    """
    assert shares_subject("The fee is 1,100.", "The cap is 1,100.", ())


def test_an_identifier_is_a_subject() -> None:
    assert shares_subject("Invoice PR-4410 expires in March.", "PR-4410 was settled.", ())


def test_statements_with_no_salient_term_are_compared_anyway() -> None:
    """Refusing would silently exempt a class of memory from invalidation —
    rare, but the wrong kind of rare."""
    assert shares_subject("The price went up.", "The price went down.", ())


def test_one_side_having_no_subject_still_compares() -> None:
    assert shares_subject("Beta Payroll charges 900 INR.", "It went up again.", ENTITIES)


# ----------------------------------------------------------- candidate filters


def pairs(*items: tuple[Memory, float]) -> list[tuple[Memory, float]]:
    return list(items)


def test_a_distant_neighbour_is_not_a_candidate() -> None:
    far = memory("Beta Payroll charges 1,100 INR.")

    assert (
        candidates_for_contradiction(
            "Beta Payroll charges 900 INR.",
            pairs((far, CONTRADICTION_DISTANCE + 0.1)),
            entities=ENTITIES,
        )
        == []
    )


def test_a_close_neighbour_about_the_same_subject_is_a_candidate() -> None:
    held = memory("Beta Payroll charges 1,100 INR.")

    assert candidates_for_contradiction(
        "Beta Payroll charges 900 INR.", pairs((held, 0.2)), entities=ENTITIES
    ) == [held]


def test_a_close_neighbour_about_another_subject_is_filtered_before_the_model() -> None:
    """Which is the saving that matters: this pair would cost a model call and
    the answer would sometimes be wrong."""
    other = memory("Gamma HR charges 1,250 INR.")

    assert (
        candidates_for_contradiction(
            "Beta Payroll charges 900 INR.", pairs((other, 0.1)), entities=ENTITIES
        )
        == []
    )


def test_reflections_are_never_invalidated_by_an_observation() -> None:
    """A reflection is a conclusion drawn from evidence that still exists.
    Retiring it would break the provenance chain 7.1 built, and the conclusion
    was not wrong — the world moved."""
    conclusion = memory("Beta Payroll concedes when I wait.", kind="reflection")
    summary = memory("Across rounds 1-6 Beta's price fell.", kind="summary")

    assert (
        candidates_for_contradiction(
            "Beta Payroll refused to go below 900 INR.",
            pairs((conclusion, 0.1), (summary, 0.1)),
            entities=ENTITIES,
        )
        == []
    )


def test_beliefs_can_be_contradicted() -> None:
    """Unlike reflections: a belief is a claim about the world, which is exactly
    what new evidence bears on, and 7.4 revises them."""
    belief = memory("Beta Payroll will not go below 1,000 INR.", kind="belief")

    assert candidates_for_contradiction(
        "Beta Payroll offered 900 INR.", pairs((belief, 0.2)), entities=ENTITIES
    ) == [belief]


def test_the_candidate_list_is_capped() -> None:
    """A new memory contradicts one held claim in practice; without a cap a dense
    corpus turns one write into fifteen model calls."""
    held = [memory(f"Beta Payroll charges {1000 + index} INR.") for index in range(10)]

    candidates = candidates_for_contradiction(
        "Beta Payroll charges 900 INR.",
        pairs(*((item, 0.2) for item in held)),
        entities=ENTITIES,
    )

    assert len(candidates) == MAX_CANDIDATES


def test_candidates_keep_the_order_they_arrived_in() -> None:
    """Retrieval ordered them by distance, so the cap keeps the nearest."""
    near = memory("Beta Payroll charges 1,100 INR.")
    further = memory("Beta Payroll quoted 1,400 INR once.")

    candidates = candidates_for_contradiction(
        "Beta Payroll charges 900 INR.",
        pairs((near, 0.1), (further, 0.3)),
        entities=ENTITIES,
    )

    assert candidates == [near, further]


@pytest.mark.parametrize("distance", [0.0, 0.2, CONTRADICTION_DISTANCE])
def test_the_distance_bound_is_inclusive(distance: float) -> None:
    held = memory("Beta Payroll charges 1,100 INR.")

    assert candidates_for_contradiction(
        "Beta Payroll charges 900 INR.", pairs((held, distance)), entities=ENTITIES
    ) == [held]
