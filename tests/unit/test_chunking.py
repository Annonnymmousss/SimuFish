"""Chunking, and finding a quote back in the text it came from.

Two properties carry everything downstream: a chunk's text is a *slice* of its
document, so an offset into one is an offset into the other plus a constant; and a
located span, read back out of the document, is the quote it claims to be. The
property tests assert exactly that, because a citation that quotes the right words
from the wrong place is the kind of bug nobody notices until a report is wrong.
"""

from __future__ import annotations

from itertools import pairwise

import pytest
from app.agents.chunking import (
    DEFAULT_MAX_TOKENS,
    SCENARIO_DOC,
    Chunk,
    chunk_document,
    chunk_sources,
    locate,
)
from app.llm.base import approx_tokens
from hypothesis import assume, given, settings
from hypothesis import strategies as st

SCENARIO = "A new AI HR-tech startup enters the Indian SMB market at 999 INR per seat."

PARAGRAPHS = "\n\n".join(
    [
        "Acme HR launched in Bengaluru in March.",
        "Beta Payroll has served Indian SMBs for a decade and holds most of the market.",
        "The labour ministry requires payroll data to stay in India.",
    ]
)


def long_document(paragraphs: int = 12) -> str:
    """Comfortably more than one chunk's worth, in whole paragraphs."""
    sentence = "Beta Payroll holds most of the Indian small-business payroll market today. "
    return "\n\n".join(f"Paragraph {index}. {sentence * 6}" for index in range(paragraphs))


def many_small_paragraphs(count: int = 24) -> str:
    """Paragraphs well under the budget, so several fit in a chunk and the tail of
    one chunk can be carried into the next."""
    return "\n\n".join(
        f"Paragraph {index} records that Beta Payroll held its price." for index in range(count)
    )


# ----------------------------------------------------------------- the splitting


def test_short_text_is_one_chunk() -> None:
    [chunk] = chunk_document(SCENARIO, doc="scenario")

    assert chunk.text == SCENARIO
    assert (chunk.doc, chunk.index, chunk.start) == ("scenario", 0, 0)


def test_empty_text_produces_no_chunks() -> None:
    assert chunk_document("", doc="scenario") == []
    assert chunk_document("   \n\n  ", doc="scenario") == []


def test_paragraphs_are_kept_whole_when_they_fit() -> None:
    """Blank lines are an author's own topic boundaries — free semantics."""
    [chunk] = chunk_document(PARAGRAPHS, doc="doc_1")

    assert chunk.text == PARAGRAPHS, "one chunk, nothing re-wrapped"


def test_a_long_document_is_split_under_the_token_budget() -> None:
    chunks = chunk_document(long_document(), doc="doc_1", max_tokens=200)

    assert len(chunks) > 1
    assert all(chunk.tokens <= 200 * 1.5 for chunk in chunks), "no runaway chunk"
    assert [chunk.index for chunk in chunks] == list(range(len(chunks)))


def test_a_single_oversized_paragraph_falls_back_to_sentences() -> None:
    """Splitting mid-paragraph is a loss, so it is the fallback, not the rule."""
    paragraph = " ".join(f"Sentence number {index} says something." for index in range(120))

    chunks = chunk_document(paragraph, doc="doc_1", max_tokens=120)

    assert len(chunks) > 1
    assert all(chunk.text.strip() for chunk in chunks)


def test_chunks_overlap_so_a_fact_across_a_boundary_is_visible_to_both() -> None:
    chunks = chunk_document(many_small_paragraphs(), doc="doc_1", max_tokens=60, overlap_tokens=20)

    assert len(chunks) > 1
    for earlier, later in pairwise(chunks):
        assert later.start < earlier.end, "the next chunk starts inside the previous one"


def test_overlap_can_be_turned_off() -> None:
    chunks = chunk_document(many_small_paragraphs(), doc="doc_1", max_tokens=60, overlap_tokens=0)

    assert len(chunks) > 1
    for earlier, later in pairwise(chunks):
        assert later.start >= earlier.end


def test_chunks_of_one_paragraph_each_cannot_overlap() -> None:
    """A consequence worth knowing rather than discovering later: carrying the tail
    forward means carrying whole pieces, and when a chunk *is* one piece there is
    nothing to carry without making no progress. Overlap is a property of prose
    written in paragraphs smaller than the budget."""
    chunks = chunk_document(long_document(), doc="doc_1", max_tokens=200, overlap_tokens=60)

    assert len(chunks) > 1
    for earlier, later in pairwise(chunks):
        assert later.start >= earlier.end


def test_the_scenario_is_chunked_and_labelled_like_a_document() -> None:
    """A rule derived from the user's own prompt needs a citation too."""
    chunks = chunk_sources(SCENARIO, ["Beta Payroll holds most of the market."])

    assert [chunk.doc for chunk in chunks] == [SCENARIO_DOC, "doc_1"]
    assert chunks[0].start == 0, "offsets are per document, so each starts at zero"
    assert chunks[1].start == 0


def test_each_document_keeps_its_own_label() -> None:
    chunks = chunk_sources(SCENARIO, ["First document.", "Second document."])

    assert [chunk.doc for chunk in chunks] == [SCENARIO_DOC, "doc_1", "doc_2"]


# -------------------------------------------------------------------- locating


def test_a_quote_is_found_with_an_absolute_span() -> None:
    chunks = chunk_sources(SCENARIO)

    where = locate("999 INR per seat", chunks)

    assert where is not None
    assert (where.doc, where.chunk) == (SCENARIO_DOC, 0)
    assert SCENARIO[where.start : where.end] == "999 INR per seat"


def test_a_quote_re_wrapped_by_the_model_is_still_found() -> None:
    """A model turning a line break into a space is not a fabrication."""
    text = "Beta Payroll has served\nIndian SMBs for a decade."
    chunks = chunk_document(text, doc="doc_1")

    where = locate("Beta Payroll has served Indian SMBs", chunks)

    assert where is not None
    assert text[where.start : where.end] == "Beta Payroll has served\nIndian SMBs"


def test_a_quote_with_the_wrong_case_is_still_found() -> None:
    chunks = chunk_sources(SCENARIO)

    where = locate("indian smb market", chunks)

    assert where is not None
    assert SCENARIO[where.start : where.end] == "Indian SMB market"


@pytest.mark.parametrize(
    "evidence",
    ["", "   ", "a price war broke out in Q3", "999 USD per seat"],
    ids=["empty", "blank", "invented", "altered-number"],
)
def test_a_quote_that_is_not_in_the_text_is_not_found(evidence: str) -> None:
    """The whole point: an evidence span that is not in the source is the most
    expensive kind of hallucination, because it looks exactly like a citation."""
    assert locate(evidence, chunk_sources(SCENARIO)) is None


def test_a_span_points_into_the_document_not_into_the_chunk() -> None:
    """What makes a citation survive re-chunking: change the budget and every
    boundary moves, but the offsets still name the same sentence."""
    document = long_document()
    needle = "Paragraph 9."
    coarse = locate(needle, chunk_document(document, doc="doc_1", max_tokens=200))
    fine = locate(needle, chunk_document(document, doc="doc_1", max_tokens=80))

    assert coarse is not None and fine is not None
    assert (coarse.start, coarse.end) == (fine.start, fine.end)
    assert document[coarse.start : coarse.end] == needle
    assert coarse.chunk != fine.chunk, "different chunking, same span"


# ------------------------------------------------------------------ properties

prose = st.lists(
    st.text(
        alphabet=st.characters(min_codepoint=32, max_codepoint=126), min_size=1, max_size=200
    ).filter(lambda value: value.strip()),
    min_size=1,
    max_size=8,
).map(lambda paragraphs: "\n\n".join(paragraphs))


@given(text=prose, budget=st.integers(min_value=20, max_value=300))
@settings(max_examples=60)
def test_every_chunk_is_a_slice_of_its_document(text: str, budget: int) -> None:
    """The invariant the offsets rest on. If a chunk were re-joined from its
    paragraphs instead of sliced, every span after the first would be wrong by
    however much whitespace the join failed to reproduce."""
    for chunk in chunk_document(text, doc="doc_1", max_tokens=budget):
        assert text[chunk.start : chunk.end] == chunk.text


@given(text=prose, budget=st.integers(min_value=20, max_value=300))
@settings(max_examples=60)
def test_chunking_covers_the_whole_document(text: str, budget: int) -> None:
    """Nothing silently dropped: every non-blank paragraph is inside some chunk."""
    chunks = chunk_document(text, doc="doc_1", max_tokens=budget)
    covered = "".join(chunk.text for chunk in chunks)

    for paragraph in text.split("\n\n"):
        if paragraph.strip():
            assert paragraph.strip() in covered or paragraph.strip() in text[: chunks[-1].end]


@given(text=prose, budget=st.integers(min_value=40, max_value=300))
@settings(max_examples=60)
def test_a_located_span_reads_back_as_the_quote_it_claims_to_be(text: str, budget: int) -> None:
    """The property every citation depends on, asserted against the document
    rather than against the chunk the quote was found in."""
    chunks = chunk_document(text, doc="doc_1", max_tokens=budget)
    assume(chunks)
    # Quote the middle of the first chunk, which is text that certainly exists.
    body = chunks[0].text
    assume(len(body) > 8)
    needle = body[2 : min(len(body), 40)]
    assume(needle.strip() == needle and needle.strip())

    where = locate(needle, chunks)

    assert where is not None
    assert text[where.start : where.end] == needle


@given(text=prose, budget=st.integers(min_value=20, max_value=300))
@settings(max_examples=60)
def test_the_budget_is_only_exceeded_by_text_that_cannot_be_split(text: str, budget: int) -> None:
    """A budget that is only advisory is not a budget.

    One piece of prose can exceed it on its own — a single enormous sentence has
    nowhere left to split — so the bound is the budget *or* the largest piece,
    whichever is larger. This property is what caught the packing adding floored
    per-piece estimates instead of measuring the candidate chunk: short paragraphs
    drifted a chunk over the budget a token at a time.
    """
    biggest = max(
        (approx_tokens(piece) for piece in text.split("\n\n") if piece.strip()), default=1
    )
    limit = max(budget, biggest)

    for chunk in chunk_document(text, doc="doc_1", max_tokens=budget):
        assert chunk.tokens <= limit


def test_a_chunk_knows_where_it_ends() -> None:
    chunk = Chunk(doc="doc_1", index=0, start=10, text="abc")

    assert (chunk.end, chunk.tokens) == (13, 1)


def test_the_default_budget_is_a_sensible_fraction_of_a_context_window() -> None:
    """Chunking is about recall, not context limits — the budget should be well
    under what the model could technically swallow."""
    assert 200 <= DEFAULT_MAX_TOKENS <= 2_000
