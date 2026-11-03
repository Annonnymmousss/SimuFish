"""Core memory: the size bound, and the guard against laundering a leak.

The block is the one place in the memory layer where another agent's private
information could arrive *by hand*. Everything else is filtered by namespace at
the query — but the block is free text written by a model and prepended to every
prompt unconditionally, never passing through `nearest()`. An agent that has been
told a rival's floor price and writes it into its self-summary has moved it
somewhere no retrieval filter applies.

So `quotes_another_agent` is tested harder than anything else here, in both
directions: it has to catch copying without flagging the paraphrase of a public
fact that two agents in one market *should* both know.
"""

from __future__ import annotations

import pytest
from app.agents.tools.core_memory import (
    CoreMemoryAppendArgs,
    CoreMemoryReplaceArgs,
    quotes_another_agent,
)
from app.domain.memory import MAX_CORE_MEMORY_CHARS
from pydantic import ValidationError

PRIVATE = [
    "Privately: our true floor is 820 INR per seat before we lose money.",
    "Privately: I will walk away if they ask for more than two years.",
]


# ----------------------------------------------------------------- the guard


def test_copying_a_private_sentence_is_caught() -> None:
    block = (
        "I run a logistics firm. I know their true floor is 820 INR per seat "
        "before they lose money, so I will push harder."
    )

    quoted = quotes_another_agent(block, PRIVATE)

    assert quoted is not None
    assert "820" in quoted or "floor" in quoted


def test_the_offending_text_is_returned_so_the_refusal_can_name_it() -> None:
    """A model told only "that is not allowed" will try again with the same
    content reworded."""
    block = "Their true floor is 820 INR per seat before they lose money."

    quoted = quotes_another_agent(block, PRIVATE)

    assert quoted is not None and len(quoted.split()) >= 6


def test_a_paraphrase_of_a_public_fact_is_not_a_leak() -> None:
    """Two agents in one market should both know that Beta cut its price, and
    flagging that would make the guard unusable — which is why this compares
    word runs rather than embeddings."""
    block = "I am a buyer. Beta Payroll has been cutting its price all quarter."
    public = ["Beta Payroll cut its price to 900 INR per seat."]

    assert quotes_another_agent(block, public) is None


def test_a_short_coincidental_overlap_is_not_a_quote() -> None:
    """Shorter than the window, so "per seat before" in common is coincidence
    rather than copying."""
    block = "I negotiate per seat before each renewal."

    assert quotes_another_agent(block, PRIVATE) is None


def test_a_block_shorter_than_the_window_cannot_quote() -> None:
    assert quotes_another_agent("I am a buyer.", PRIVATE) is None


def test_nothing_private_means_nothing_to_quote() -> None:
    assert quotes_another_agent("Their floor is 820 INR per seat before they lose", []) is None


def test_the_comparison_ignores_case_and_punctuation() -> None:
    """A model that retypes a sentence will not retype its commas."""
    block = "their TRUE floor is 820 inr per seat, before they lose money"

    assert quotes_another_agent(block, PRIVATE) is not None


# ------------------------------------------------------------------ the bounds


def test_a_block_over_the_cap_is_refused_by_the_argument_model() -> None:
    """Before the handler runs, so the model gets a correctable envelope rather
    than a database error three layers down."""
    with pytest.raises(ValidationError):
        CoreMemoryReplaceArgs(block="x" * (MAX_CORE_MEMORY_CHARS + 1), reason="too long")


def test_an_empty_block_is_refused() -> None:
    """Clearing the block entirely is not an edit an agent should make by
    accident; there is no self-summary that is better empty."""
    with pytest.raises(ValidationError):
        CoreMemoryReplaceArgs(block="", reason="clearing it")


def test_an_edit_must_say_why() -> None:
    """The reason is the edit history the roadmap asks for, so it is required
    rather than optional."""
    with pytest.raises(ValidationError):
        CoreMemoryReplaceArgs(block="I am a buyer.", reason="")
    with pytest.raises(ValidationError):
        CoreMemoryAppendArgs(addition="I now trust buyer_2.", reason="x")


def test_the_arguments_never_name_an_agent() -> None:
    """The identity comes from the turn's ambient context, not from a field the
    model fills in — an agent that could name the block it was editing would be
    one hallucinated field away from writing into a rival's."""
    fields = set(CoreMemoryReplaceArgs.model_fields) | set(CoreMemoryAppendArgs.model_fields)

    assert not {"agent_id", "agent", "run_id", "scope"} & fields
    assert fields == {"block", "reason", "addition"}
