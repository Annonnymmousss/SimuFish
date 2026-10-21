"""Applying a human review to a draft world: merge semantics and atomicity.

These tests are about the rules of the merge, not about the graph that calls it:
what survives an edit, what follows from a deletion, and what makes a whole round
come back refused.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.domain.review import (
    EntityEdit,
    RelationshipEdit,
    ReviewEdits,
    RuleEdit,
    apply_review,
)

ACME: dict[str, Any] = {
    "name": "Acme HR",
    "type": "company",
    "summary": "An HR-tech entrant.",
    "confidence": 0.9,
    "evidence": "a new AI HR-tech startup enters",
    "aliases": ("Acme Inc.",),
}
BETA: dict[str, Any] = {
    "name": "Beta Payroll",
    "type": "company",
    "summary": "An incumbent payroll vendor.",
    "confidence": 0.8,
    "evidence": "the Indian SMB market",
    "aliases": (),
}
EDGE: dict[str, Any] = {
    "source": "Acme HR",
    "target": "Beta Payroll",
    "type": "competes_with",
    "strength": 0.7,
    "confidence": 0.8,
    "evidence": "competing for the same Indian SMB buyers",
    "note": "",
}
RULE: dict[str, Any] = {
    "kind": "pricing",
    "statement": "Seats cannot be sold below 999 INR.",
    "enforced_by": "code",
    "confidence": 0.8,
    "evidence": "999 INR per seat",
}


def review(**kwargs: Any) -> ReviewEdits:
    return ReviewEdits.model_validate(kwargs)


def draft(**overrides: Any) -> dict[str, Any]:
    return {
        "entities": [ACME, BETA],
        "relationships": [EDGE],
        "rules": [RULE],
        **overrides,
    }


# ------------------------------------------------------------------- the merge


def test_an_edit_changes_the_named_field_and_nothing_else() -> None:
    """The point of merging: a reviewer corrects one field without having to
    retype — or silently discard — the evidence span behind it."""
    outcome = apply_review(
        **draft(), edits=review(entities={"Acme HR": {"confidence": 0.5, "type": "product"}})
    )

    assert outcome.applied
    acme = outcome.entities[0]
    assert acme["confidence"] == 0.5
    assert acme["type"] == "product"
    assert acme["summary"] == ACME["summary"], "an untouched field survives"
    assert acme["evidence"] == ACME["evidence"], "so does the evidence it was extracted from"
    assert tuple(acme["aliases"]) == ("Acme Inc.",), "and the aliases resolution folded in"


def test_every_change_is_recorded_with_its_before_and_after() -> None:
    outcome = apply_review(**draft(), edits=review(entities={"Acme HR": {"confidence": 0.5}}))

    [change] = outcome.changes
    assert (change.target, change.key, change.field) == ("entity", "Acme HR", "confidence")
    assert (change.before, change.after) == (0.9, 0.5)
    assert change.cause == "edit"


def test_an_edit_that_changes_nothing_is_not_recorded_as_a_change() -> None:
    """A review screen posts every field it rendered; only the moved ones are news."""
    outcome = apply_review(**draft(), edits=review(entities={"Acme HR": {"confidence": 0.9}}))

    assert outcome.applied
    assert outcome.changes == []


def test_relationships_and_rules_merge_the_same_way() -> None:
    outcome = apply_review(
        **draft(),
        edits=review(
            relationships={"Acme HR|competes_with|Beta Payroll": {"strength": 0.2}},
            rules={"0": {"enforced_by": "llm"}},
        ),
    )

    assert outcome.relationships[0]["strength"] == 0.2
    assert outcome.relationships[0]["note"] == "", "untouched"
    assert outcome.rules[0]["enforced_by"] == "llm"
    assert outcome.rules[0]["statement"] == RULE["statement"], "untouched"


def test_a_rule_is_addressed_by_its_position_in_the_draft() -> None:
    """Rules have no natural name. The draft cannot move while the reviewer is
    looking at it, because the graph is suspended on them."""
    outcome = apply_review(
        entities=[],
        relationships=[],
        rules=[RULE, {**RULE, "kind": "legal"}],
        edits=review(rules={"1": {"confidence": 0.1}}),
    )

    assert [rule["confidence"] for rule in outcome.rules] == [0.8, 0.1]


# ----------------------------------------------------------------- consequences


def test_dropping_an_entity_takes_its_relationships_with_it() -> None:
    """An edge to an entity that no longer exists is the dangling endpoint the
    extraction gate refuses; a deletion must not be allowed to create one."""
    outcome = apply_review(**draft(), edits=review(drop_entities=["Beta Payroll"]))

    assert [entity["name"] for entity in outcome.entities] == ["Acme HR"]
    assert outcome.relationships == []
    cascaded = [change for change in outcome.changes if change.cause == "cascade"]
    assert [change.field for change in cascaded] == ["dropped"]
    assert cascaded[0].target == "relationship"


def test_a_dropped_item_keeps_its_whole_body_in_the_record() -> None:
    """What makes a deletion reversible from the audit trail alone."""
    outcome = apply_review(**draft(), edits=review(drop_rules=["0"]))

    [change] = outcome.changes
    assert change.field == "dropped"
    assert change.before == RULE
    assert change.after is None
    assert outcome.rules == []


def test_renaming_an_entity_repoints_the_edges_that_named_it() -> None:
    outcome = apply_review(**draft(), edits=review(entities={"Acme HR": {"name": "Acme HR Ltd"}}))

    assert outcome.applied
    assert outcome.relationships[0]["source"] == "Acme HR Ltd"
    cascaded = [change for change in outcome.changes if change.cause == "cascade"]
    assert [(change.field, change.before, change.after) for change in cascaded] == [
        ("source", "Acme HR", "Acme HR Ltd")
    ]


def test_an_edge_pointed_at_its_own_source_is_refused() -> None:
    """An edge from a thing to itself asserts nothing about the world. Resolution
    drops these silently when *it* merges two names; a reviewer typed theirs, so
    they hear about it instead."""
    outcome = apply_review(
        **draft(),
        edits=review(
            relationships={"Acme HR|competes_with|Beta Payroll": {"source": "Beta Payroll"}}
        ),
    )

    assert not outcome.applied
    assert outcome.rejections == [
        "relationship 'Beta Payroll|competes_with|Beta Payroll' joins an entity to itself"
    ]


# -------------------------------------------------------------------- refusals


def test_a_round_is_refused_whole_and_changes_nothing() -> None:
    """Atomic by design: a half-applied round leaves the reviewer reading a draft
    that is neither what the model produced nor what they asked for."""
    outcome = apply_review(
        **draft(),
        edits=review(entities={"Acme HR": {"confidence": 0.1}, "Ghost Corp": {"confidence": 0.9}}),
    )

    assert not outcome.applied
    assert outcome.rejections == ["entity 'Ghost Corp' is not in this draft"]
    assert outcome.entities[0]["confidence"] == 0.9, "the valid half was not applied either"
    assert outcome.changes == [], "nothing happened, so nothing is recorded as having happened"


@pytest.mark.parametrize(
    ("edits", "expected"),
    [
        (review(drop_entities=["Ghost Corp"]), "entity 'Ghost Corp' is not in this draft"),
        (review(relationships={"a|competes_with|b": {}}), "relationship 'a|competes_with|b'"),
        (review(rules={"7": {}}), "rule '7' is not in this draft"),
    ],
    ids=["unknown-drop", "unknown-edge", "rule-index-out-of-range"],
)
def test_a_key_the_draft_does_not_have_is_named_in_the_refusal(
    edits: ReviewEdits, expected: str
) -> None:
    outcome = apply_review(**draft(), edits=edits)

    assert not outcome.applied
    assert any(expected in reason for reason in outcome.rejections)


def test_a_reviewer_may_not_introduce_an_entity_by_naming_it_in_an_edge() -> None:
    """Gate 2 again, this time against a human: extraction is not allowed to
    invent nodes in edges, and neither is review."""
    outcome = apply_review(
        **draft(),
        edits=review(relationships={"Acme HR|competes_with|Beta Payroll": {"target": "Ghost"}}),
    )

    assert not outcome.applied
    assert outcome.rejections == ["relationship endpoint 'Ghost' is not an entity in this draft"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Beta Payroll", "two entities are now both named 'Beta Payroll'"),
        # Resolution deduplicated these names once already, so a rename that
        # lands on another entity's *normalised* key is the same mistake.
        (
            "Beta Payroll Inc.",
            "entities 'Beta Payroll Inc.' and 'Beta Payroll' are now the same name",
        ),
    ],
    ids=["exact", "normalised"],
)
def test_renaming_an_entity_onto_another_one_is_refused(name: str, expected: str) -> None:
    """Merging two entities because a reviewer retyped one would throw away the
    entity they were not looking at. Which of the two survives is their call."""
    outcome = apply_review(**draft(), edits=review(entities={"Acme HR": {"name": name}}))

    assert not outcome.applied
    # The collision is reported first. A second reason may follow it — the edge
    # between the two would have become a self-loop — and that is worth saying
    # too: it is what the reviewer would have lost had this been merged.
    assert outcome.rejections[0] == expected


def test_an_edit_the_domain_model_refuses_is_reported_not_applied() -> None:
    """The last gate. The API's edit models carry the same constraints, so this
    fires only for callers that did not come through them — and it is what keeps
    a world that fails its own invariants out of a run."""
    outcome = apply_review(
        entities=[{**ACME, "type": "company"}],
        relationships=[],
        rules=[],
        edits=ReviewEdits.model_construct(
            entities={"Acme HR": EntityEdit.model_construct(summary="no")}
        ),
    )

    assert not outcome.applied
    assert any("summary" in reason for reason in outcome.rejections)


# ---------------------------------------------------------------------- shapes


def test_an_empty_review_is_recognisable_as_empty() -> None:
    assert ReviewEdits().is_empty
    assert not review(drop_rules=["0"]).is_empty


def test_an_unknown_edit_field_is_refused_at_the_shape() -> None:
    """Enums and bounds live on the edit models, so a bad edit never reaches a
    graph node — where the only remedy left would be to suspend and ask again."""
    with pytest.raises(ValueError, match=r"extra_forbidden|Extra inputs"):
        EntityEdit.model_validate({"colour": "blue"})
    with pytest.raises(ValueError, match=r"less_than_equal|literal_error"):
        RelationshipEdit.model_validate({"strength": 4.0})
    with pytest.raises(ValueError, match=r"literal_error|Input should be"):
        RuleEdit.model_validate({"enforced_by": "vibes"})
