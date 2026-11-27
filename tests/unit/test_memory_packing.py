"""Packing: a hard budget, whole items, and citable tags.

The three failures this guards against are all silent in the output. A context
that creeps over budget fails a run sixteen agents later against a
tokens-per-minute ceiling. A truncated memory makes an agent act on a price that
was never offered. An untraceable citation makes the decision inspector — the
whole point of recording provenance — unable to answer "why did it do that".
"""

from __future__ import annotations

import uuid

import pytest
from app.domain.memory import CoreMemory, Memory
from app.llm.base import approx_tokens
from app.memory.packing import (
    DEFAULT_BUDGET_TOKENS,
    TAG_LENGTH,
    PackedContext,
    _chars_for,
    pack,
    parse_citations,
    render,
    tag_for,
)
from hypothesis import given, settings
from hypothesis import strategies as st

RUN = uuid.uuid4()


def memory(text: str, *, round_number: int = 3, identifier: uuid.UUID | None = None) -> Memory:
    return Memory(
        id=identifier or uuid.uuid4(),
        run_id=RUN,
        agent_id="buyer_1",
        kind="observation",
        text=text,
        importance=5,
        round=round_number,
        valid_from=round_number,
        dedupe_key=f"key-{text[:20]}-{round_number}",
    )


def core(block: str) -> CoreMemory:
    return CoreMemory(run_id=RUN, agent_id="buyer_1", block=block, updated_round=3)


# ------------------------------------------------------------------ the budget


def test_the_budget_is_expressed_in_the_projects_own_token_count() -> None:
    """Derived from `approx_tokens`, not hard-coded: a packer with its own
    estimator would report a budget the ledger disagreed with."""
    assert approx_tokens(_chars_for(900)) == 900


def test_a_context_that_fits_is_packed_whole() -> None:
    memories = [memory(f"Beta Payroll moved its price to {900 + index} INR.") for index in range(5)]

    packed = pack(memories)

    assert len(packed.items) == 5
    assert packed.dropped == ()
    assert packed.tokens <= DEFAULT_BUDGET_TOKENS


def test_overflow_drops_rather_than_truncating() -> None:
    """A memory cut mid-sentence is worse than one omitted: the agent reads
    "lowered its quote to 1," and acts on a price nobody offered."""
    long_memory = memory("x" * 1_900)
    memories = [long_memory, memory("y" * 1_900), memory("short one")]

    packed = pack(memories, budget_tokens=600)

    assert all(item.line.endswith(item.memory.text) for item in packed.items)
    assert packed.dropped, "something had to go"
    for item in packed.items:
        assert item.memory.text in item.line, "no item is abbreviated"


def test_a_lower_ranked_item_can_fill_space_a_larger_one_could_not() -> None:
    """Skipping and continuing rather than stopping at the first overflow. The
    guarantee that matters is "nothing better was dropped for something worse",
    which skipping preserves while leaving less budget unused."""
    memories = [memory("a" * 1_200), memory("b" * 1_900), memory("c" * 100)]

    packed = pack(memories, budget_tokens=400)

    kept = [item.memory.text[0] for item in packed.items]
    assert kept == ["a", "c"]
    assert list(packed.dropped) == [memories[1].id]


@settings(max_examples=120, deadline=None)
@given(
    texts=st.lists(
        st.text(
            alphabet=st.characters(min_codepoint=32, max_codepoint=126), min_size=1, max_size=400
        ),
        min_size=0,
        max_size=40,
    ),
    block=st.text(
        alphabet=st.characters(min_codepoint=32, max_codepoint=126), min_size=0, max_size=900
    ),
    budget=st.integers(min_value=300, max_value=1_200),
)
def test_the_packed_context_never_exceeds_its_budget(
    texts: list[str], block: str, budget: int
) -> None:
    """The roadmap asks for an assertion in code; this is the property behind it.

    Generated rather than enumerated because the failure mode is an off-by-one in
    separator accounting, which shows up only at the boundary — and the boundary
    moves with every item's length.
    """
    memories = [memory(text) for text in texts if text.strip()]

    packed = pack(memories, core=core(block), budget_tokens=budget)

    assert len(packed.text) <= _chars_for(budget)
    assert packed.tokens <= budget
    assert len(packed.items) + len(packed.dropped) == len(memories)


def test_one_maximal_memory_can_consume_half_the_budget() -> None:
    """Worth knowing rather than guarding against. The schema caps a memory at
    2,000 characters (5.1), which is 500 of the 900 tokens — so two verbose
    memories fill the context. The cap is what makes that bounded at all; the
    write path's compression (5.4) is what keeps real memories to one sentence.
    """
    packed = pack([memory("x" * 2_000), memory("y" * 2_000)])

    assert len(packed.items) == 1
    assert len(packed.dropped) == 1
    assert packed.tokens <= DEFAULT_BUDGET_TOKENS


def test_an_empty_retrieval_packs_to_the_core_block_alone() -> None:
    packed = pack([], core=core("I am a 40-person logistics firm."))

    assert packed.text == "I am a 40-person logistics firm."
    assert packed.items == ()


def test_nothing_at_all_packs_to_nothing() -> None:
    packed = pack([])

    assert packed.text == ""
    assert packed.tokens <= DEFAULT_BUDGET_TOKENS


# ------------------------------------------------------------- the core block


def test_the_core_block_is_always_first() -> None:
    """An agent that forgets who it is behaves worse than one that forgets a
    price."""
    packed = pack([memory("Beta cut its price.")], core=core("I am a logistics firm."))

    assert packed.text.startswith("I am a logistics firm.")
    assert "Beta cut its price." in packed.text


def test_the_core_block_is_never_dropped_to_fit_memories() -> None:
    packed = pack(
        [memory("z" * 1_000) for _ in range(5)],
        core=core("I am a logistics firm."),
        budget_tokens=400,
    )

    assert packed.text.startswith("I am a logistics firm.")
    assert packed.core_chars == len("I am a logistics firm.")


def test_a_budget_too_small_for_the_core_block_is_a_configuration_error() -> None:
    """Rather than silently dropping the one thing the roadmap says is always
    prepended. The schema caps the block at 1,000 characters, so a 900-token
    budget cannot hit this."""
    with pytest.raises(ValueError, match="smaller than the core block"):
        pack([], core=core("x" * 900), budget_tokens=100)


# ------------------------------------------------------------------- dedup


def test_the_same_memory_twice_costs_one_slot() -> None:
    identifier = uuid.uuid4()
    duplicate = memory("Beta cut its price.", identifier=identifier)

    packed = pack([duplicate, duplicate, memory("Gamma raised its price.")])

    assert len(packed.items) == 2
    assert list(packed.dropped) == [identifier]


def test_two_ids_with_the_same_text_also_cost_one_slot() -> None:
    """Which happens after a replay or a merge. Spending budget on both is loss
    with no upside."""
    packed = pack(
        [memory("Beta  cut its price."), memory("beta cut its PRICE."), memory("Something else.")]
    )

    assert len(packed.items) == 2


# -------------------------------------------------------------------- tags


def test_a_tag_is_short_because_a_uuid_is_expensive() -> None:
    """A full UUID costs about nine tokens an item — seventy of nine hundred for
    eight memories."""
    item = memory("Beta cut its price.")
    tag = tag_for(item, set())

    assert len(tag) == TAG_LENGTH
    assert item.id.hex.startswith(tag)


def test_a_colliding_tag_is_lengthened_not_suffixed() -> None:
    """A longer prefix of the same id is still a prefix, so a tag always resolves
    by prefix and needs no separate mapping."""
    shared = uuid.uuid4().hex
    first = memory("one", identifier=uuid.UUID(shared))
    second_hex = shared[:TAG_LENGTH] + uuid.uuid4().hex[TAG_LENGTH:]
    second = memory("two", identifier=uuid.UUID(second_hex))
    taken: set[str] = set()

    first_tag = tag_for(first, taken)
    second_tag = tag_for(second, taken)

    assert first_tag != second_tag
    assert second.id.hex.startswith(second_tag)
    assert len(second_tag) > TAG_LENGTH


def test_the_rendered_line_shows_the_round_and_not_the_importance() -> None:
    """The round orders events, which an agent reasoning about a sequence needs.
    Importance is a retrieval signal, and showing it invites the model to argue
    with the scorer instead of using the memory."""
    line = render(memory("Beta cut its price.", round_number=7), "abcd1234")

    assert line == "[m:abcd1234] (round 7) Beta cut its price."


# ---------------------------------------------------------------- citations


def test_a_citation_resolves_back_to_the_memory() -> None:
    """What makes `PendingAction.cites` and the decision inspector possible."""
    first, second = memory("Beta cut its price."), memory("Gamma raised its price.")
    packed = pack([first, second])
    tags = [item.tag for item in packed.items]

    cited = parse_citations(f"They are cheaper now [m:{tags[0]}], so I will wait.", packed)

    assert cited == [first.id]


def test_several_citations_come_back_in_order_without_repeats() -> None:
    memories = [memory(f"thing {index}") for index in range(3)]
    packed = pack(memories)
    tags = [item.tag for item in packed.items]

    cited = parse_citations(f"[m:{tags[2]}] and [m:{tags[0]}] and again [m:{tags[2]}]", packed)

    assert cited == [memories[2].id, memories[0].id]


def test_an_invented_citation_is_ignored_rather_than_raising() -> None:
    """A model that cites nothing real has done something worth recording, and
    the place to record it is the inspector showing a claim with nothing behind
    it — not an exception that loses the whole turn."""
    packed = pack([memory("Beta cut its price.")])

    assert parse_citations("as shown in [m:deadbeef]", packed) == []


def test_a_citation_that_copied_extra_characters_still_resolves() -> None:
    """Models truncate and extend identifiers. Prefix matching absorbs both."""
    item = memory("Beta cut its price.")
    packed = pack([item])
    full = item.id.hex

    assert parse_citations(f"[m:{full[: TAG_LENGTH + 4]}]", packed) == [item.id]


def test_text_with_no_citations_resolves_to_nothing() -> None:
    packed = pack([memory("Beta cut its price.")])

    assert parse_citations("I will wait and see.", packed) == []
    assert parse_citations("", PackedContext(text="")) == []


def test_source_aware_packing_keeps_independent_corroboration() -> None:
    a = memory("Audited cash flow is positive.").model_copy(
        update={"provenance": {"actor_id": "auditor_a"}}
    )
    b = a.model_copy(update={"id": uuid.uuid4(), "provenance": {"actor_id": "auditor_b"}})
    assert len(pack([a, b]).items) == 1, "the frozen text-only mode is unchanged"
    packed = pack([a, b], preserve_sources=True)
    assert len(packed.items) == 2
    assert {item.memory.id for item in packed.items} == {a.id, b.id}
    assert 'source "auditor_a"' in packed.text and 'source "auditor_b"' in packed.text
    assert packed.tokens <= DEFAULT_BUDGET_TOKENS


@pytest.mark.parametrize("kind", ["same_actor", "unknown_actor", "shared_event"])
def test_source_aware_mode_does_not_count_copies_as_independent(kind: str) -> None:
    a = memory("Audited cash flow is positive.")
    b = a.model_copy(update={"id": uuid.uuid4()})
    if kind == "same_actor":
        a = a.model_copy(update={"provenance": {"actor_id": "auditor_a"}})
        b = b.model_copy(update={"provenance": {"actor_id": "auditor_a"}})
    if kind == "shared_event":
        a = a.model_copy(
            update={"provenance": {"actor_id": "auditor_a"}, "source_event_ids": ("audit_event",)}
        )
        b = b.model_copy(
            update={"provenance": {"actor_id": "auditor_b"}, "source_event_ids": ("audit_event",)}
        )
    assert len(pack([a, b], preserve_sources=True).items) == 1


@given(
    count=st.integers(min_value=2, max_value=30), budget=st.integers(min_value=20, max_value=900)
)
@settings(max_examples=60, deadline=None)
def test_source_labels_are_inside_the_hard_packing_budget(count: int, budget: int) -> None:
    memories = [
        memory("A complete independently reported finding.").model_copy(
            update={"provenance": {"actor_id": f"source_{i}"}}
        )
        for i in range(count)
    ]
    packed = pack(memories, preserve_sources=True, budget_tokens=budget)
    assert packed.tokens <= budget
    assert all(item.line.endswith(item.memory.text) for item in packed.items)
