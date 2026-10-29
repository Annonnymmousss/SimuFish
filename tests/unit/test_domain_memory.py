"""The memory layer's vocabulary: two clocks, a dedupe key, and bounded text.

These are the rules the schema then enforces a second time. Both layers check,
because the domain object is what the write path builds and the constraint is
what survives a caller who bypasses it.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from app.domain.memory import (
    MAX_CORE_MEMORY_CHARS,
    MAX_MEMORY_CHARS,
    Belief,
    CoreMemory,
    Memory,
    MemoryLink,
    MemoryScope,
    dedupe_key,
    normalise_text,
)
from pydantic import ValidationError

RUN = uuid4()


def memory(**overrides: Any) -> Memory:
    return Memory.model_validate(
        {
            "id": uuid4(),
            "run_id": RUN,
            "agent_id": "buyer_1",
            "kind": "observation",
            "text": "Beta Payroll cut its price to 1,100 INR per seat.",
            "importance": 7,
            "round": 3,
            "valid_from": 3,
            "dedupe_key": "abc123",
            **overrides,
        }
    )


# ------------------------------------------------------------------- two clocks


def test_a_memory_with_no_end_is_still_true() -> None:
    assert memory().open
    assert memory().was_valid_at(99)


def test_a_closed_memory_is_still_answerable_about_the_past() -> None:
    """The reason revision closes a row instead of deleting it: a question about
    round 5 must still see what the agent believed then."""
    closed = memory(valid_from=3, valid_to=7)

    assert not closed.open
    assert closed.was_valid_at(5), "true when it was asked about"
    assert not closed.was_valid_at(7), "and not from the round it was closed"
    assert not closed.was_valid_at(2), "nor before it began"


def test_validity_cannot_run_backwards() -> None:
    with pytest.raises(ValidationError, match="before it started"):
        memory(valid_from=5, valid_to=2)


def test_a_superseded_memory_is_not_open_even_while_still_valid() -> None:
    """Reconciliation can replace a memory without closing its world validity;
    either marker is enough to keep it out of what retrieval offers."""
    replaced = memory(superseded_by=uuid4())

    assert not replaced.open
    assert replaced.was_valid_at(replaced.round), "it was true then, and is cited as such"


def test_a_memory_cannot_supersede_itself() -> None:
    identifier = uuid4()
    with pytest.raises(ValidationError, match="supersede itself"):
        memory(id=identifier, superseded_by=identifier)


# ------------------------------------------------------------------ the dedupe key


def test_the_same_observation_twice_has_one_key() -> None:
    """What makes a replayed round idempotent."""
    first = dedupe_key("buyer_1", ("e1", "e2"), "Beta cut its price.")
    again = dedupe_key("buyer_1", ("e2", "e1"), "beta   cut its  price.")

    assert first == again, "event order and spacing are not differences"


@pytest.mark.parametrize(
    ("agent", "events", "text"),
    [
        ("buyer_2", ("e1",), "Beta cut its price."),
        ("buyer_1", ("e9",), "Beta cut its price."),
        ("buyer_1", ("e1",), "Beta raised its price."),
    ],
    ids=["another-agent", "another-event", "another-claim"],
)
def test_anything_that_makes_it_a_different_memory_changes_the_key(
    agent: str, events: tuple[str, ...], text: str
) -> None:
    assert dedupe_key(agent, events, text) != dedupe_key("buyer_1", ("e1",), "Beta cut its price.")


def test_the_round_is_deliberately_not_in_the_key() -> None:
    """A replay re-runs the same round and must collide. The same observation
    arriving later is a new memory anyway, because its events differ."""
    assert dedupe_key("a", ("e1",), "x y") == dedupe_key("a", ("e1",), "X  Y")


def test_normalising_folds_only_what_is_never_meaningful() -> None:
    assert normalise_text("  Beta   Payroll\ncut prices ") == "beta payroll cut prices"


# --------------------------------------------------------------------- bounds


def test_memory_text_is_bounded() -> None:
    """An embedding model truncates at 512 tokens, so anything longer would be
    stored and never retrieved."""
    with pytest.raises(ValidationError):
        memory(text="x" * (MAX_MEMORY_CHARS + 1))


def test_core_memory_is_bounded_because_it_is_a_context_budget() -> None:
    with pytest.raises(ValidationError):
        CoreMemory(run_id=RUN, agent_id="a", block="x" * (MAX_CORE_MEMORY_CHARS + 1))


def test_core_memory_starts_empty_rather_than_absent() -> None:
    block = CoreMemory(run_id=RUN, agent_id="a")

    assert block.block == ""
    assert block.updated_round == 0


@pytest.mark.parametrize("importance", [0, 11, -1])
def test_importance_is_the_scale_the_scorer_returns(importance: int) -> None:
    with pytest.raises(ValidationError):
        memory(importance=importance)


@pytest.mark.parametrize("decay", [-0.1, 1.1])
def test_decay_is_a_fraction(decay: float) -> None:
    with pytest.raises(ValidationError):
        memory(decay=decay)


# ---------------------------------------------------------------------- scope


def test_a_memory_knows_which_namespace_it_belongs_to() -> None:
    assert memory().scope == MemoryScope(run_id=RUN, agent_id="buyer_1")


def test_two_agents_in_one_run_are_different_scopes() -> None:
    assert MemoryScope(run_id=RUN, agent_id="a") != MemoryScope(run_id=RUN, agent_id="b")


def test_one_agent_in_two_runs_is_also_two_scopes() -> None:
    """Cross-run leakage would make an A/B comparison meaningless in exactly the
    same way cross-agent leakage makes a round meaningless."""
    assert MemoryScope(run_id=RUN, agent_id="a") != MemoryScope(run_id=uuid4(), agent_id="a")


# --------------------------------------------------------------- links, beliefs


def test_a_memory_cannot_link_to_itself() -> None:
    identifier = uuid4()
    with pytest.raises(ValidationError, match="link to itself"):
        MemoryLink(id=uuid4(), source_id=identifier, target_id=identifier, kind="contradicts")


def test_a_belief_is_a_triple_so_revision_can_find_it_again() -> None:
    belief = Belief(
        id=uuid4(),
        run_id=RUN,
        agent_id="buyer_1",
        subject="Beta Payroll",
        predicate="will_match",
        object="a price cut within two rounds",
        confidence=0.6,
        updated_round=4,
    )

    assert belief.scope == MemoryScope(run_id=RUN, agent_id="buyer_1")
    assert belief.confidence == 0.6


@pytest.mark.parametrize("confidence", [-0.1, 1.5])
def test_a_belief_confidence_is_a_fraction(confidence: float) -> None:
    with pytest.raises(ValidationError):
        Belief(
            id=uuid4(),
            run_id=RUN,
            agent_id="a",
            subject="s",
            predicate="p",
            object="o",
            confidence=confidence,
            updated_round=0,
        )
