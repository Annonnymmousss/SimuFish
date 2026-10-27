"""Cutting source documents into pieces an extractor can read, and finding quotes back.

Two jobs that are really one: a chunk is both *what the model is shown* and *what a
citation points into*, so the same offsets have to serve both.

**Why chunk at all.** Not context limits — Gemini Flash would swallow a seed document
whole. Recall is the reason: asked for every entity in four thousand words, a model
returns the ones from the beginning and the end and quietly drops the middle. Asked
the same question about eight hundred words, it returns them all. Chunking trades one
call for several in exchange for not having to trust a long-context recall curve.

**The chunking choices, and why each one.**

* **Paragraph-first.** Blank lines are an author's own topic boundaries, which makes
  them free semantics — no model call, no embedding, no similarity threshold to tune.
  "Semantic chunking" that *computes* boundaries is Phase 6's problem, where the text
  is memory rather than prose someone wrote in paragraphs.
* **Sentences only when a paragraph is too big on its own.** Splitting mid-paragraph
  is a loss, so it is the fallback rather than the rule.
* **A token budget, not a character budget**, because the limit being respected is
  the model's. Estimated at four characters per token, the same estimate the rate
  limiter bills against — being wrong in the same direction everywhere is worth more
  than being precise in one place.
* **Overlap in whole sentences.** A fact stated across a boundary ("Acme is the
  entrant. It prices at 999.") is invisible to both halves unless they share the
  sentence that joins them. Overlapping means some entities are extracted twice,
  which costs nothing: resolution folds duplicates and keeps both provenances, so a
  doubly-cited entity is better evidenced, not corrupted.

**Offsets are absolute within their document**, never within the chunk. A citation
has to survive re-chunking: change the budget and every chunk boundary moves, but
"characters 1,204 to 1,251 of the seed document" is still the same sentence.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.world import Provenance
from app.llm.base import approx_tokens

#: Big enough that a chunk is worth a call, small enough that recall holds up.
DEFAULT_MAX_TOKENS = 700
#: Roughly two sentences of shared context across each boundary.
DEFAULT_OVERLAP_TOKENS = 80
#: The label a scenario prompt carries, so its spans are citable like a document's.
SCENARIO_DOC = "scenario"

_PARAGRAPH = re.compile(r"\n\s*\n")
#: End of sentence followed by whitespace. Crude on purpose: the cost of a wrong
#: split here is a slightly odd chunk boundary, not a wrong answer.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class Chunk:
    """A piece of one document, and where in that document it came from."""

    doc: str
    #: Position in the sequence of chunks of this document, from 0.
    index: int
    #: Character offset of `text` within the whole document.
    start: int
    text: str

    @property
    def end(self) -> int:
        return self.start + len(self.text)

    @property
    def tokens(self) -> int:
        return approx_tokens(self.text)


@dataclass(frozen=True, slots=True)
class _Piece:
    """A paragraph or sentence, with its offset in the document."""

    start: int
    text: str


def chunk_document(
    text: str,
    *,
    doc: str,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[Chunk]:
    """Split one document into overlapping chunks, each under the token budget."""
    pieces = _split(text, max_tokens=max_tokens)
    if not pieces:
        return []

    chunks: list[Chunk] = []
    current: list[_Piece] = []
    for piece in pieces:
        # Measured on the *candidate* chunk, not as the sum of two estimates.
        # `approx_tokens` floors, so adding per-piece estimates under-counts by up
        # to a token per piece, and a chunk packed out of many short paragraphs
        # drifts over the budget a token at a time. A property test found that.
        if current and approx_tokens(_joined([*current, piece])) > max_tokens:
            chunks.append(_as_chunk(text, current, doc=doc, index=len(chunks)))
            current = _tail(current, overlap_tokens)
            # The carry must not put the next chunk over on its own. A property
            # test found an overlap of 80 tokens against a budget of 20 handing
            # the next chunk a tail that already filled it, with the piece
            # appended on top spilling past — so the tail is trimmed from the
            # front until the piece fits beside it. Dropping the oldest keeps
            # the overlap adjacent to the boundary it exists to cover.
            while current and approx_tokens(_joined([*current, piece])) > max_tokens:
                current.pop(0)
        current.append(piece)
    if current:
        chunks.append(_as_chunk(text, current, doc=doc, index=len(chunks)))
    return chunks


def chunk_sources(
    scenario: str,
    documents: Sequence[str] = (),
    *,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[Chunk]:
    """Every chunk the world builder should read, scenario first.

    The scenario is chunked like any document and labelled like one, because a
    rule derived from the user's own prompt needs a citation just as much as one
    derived from an attachment.
    """
    chunks = chunk_document(
        scenario, doc=SCENARIO_DOC, max_tokens=max_tokens, overlap_tokens=overlap_tokens
    )
    for position, document in enumerate(documents, start=1):
        chunks += chunk_document(
            document,
            doc=f"doc_{position}",
            max_tokens=max_tokens,
            overlap_tokens=overlap_tokens,
        )
    return chunks


def locate(evidence: str, chunks: Sequence[Chunk]) -> Provenance | None:
    """Where a quoted span actually occurs, or `None` if it does not.

    Three attempts, in order of how much benefit of the doubt they give: the quote
    verbatim, the quote with runs of whitespace collapsed (a model re-wrapping a
    line break is not a fabrication), and the same ignoring case. Anything that
    survives none of them was not in the text — and an "evidence" span that is not
    in the source is the most expensive kind of hallucination, because it looks
    exactly like a citation.
    """
    needle = evidence.strip()
    if not needle:
        return None
    for chunk in chunks:
        if (found := _find(needle, chunk)) is not None:
            return found
    return None


def _find(needle: str, chunk: Chunk) -> Provenance | None:
    exact = chunk.text.find(needle)
    if exact >= 0:
        return _provenance(chunk, exact, exact + len(needle))

    flat, offsets = _flatten(chunk.text)
    target = _WHITESPACE.sub(" ", needle)
    position = flat.find(target)
    if position < 0:
        lowered_flat, lowered_target = flat.lower(), target.lower()
        # Only safe while lowering preserves length; for the handful of characters
        # where it does not, the offsets would no longer line up.
        if len(lowered_flat) == len(flat) and len(lowered_target) == len(target):
            position = lowered_flat.find(lowered_target)
    if position < 0 or not target:
        return None
    return _provenance(chunk, offsets[position], offsets[position + len(target) - 1] + 1)


def _provenance(chunk: Chunk, start: int, end: int) -> Provenance:
    """Chunk-relative offsets, made absolute within the document."""
    return Provenance(
        doc=chunk.doc, chunk=chunk.index, start=chunk.start + start, end=chunk.start + end
    )


def _flatten(text: str) -> tuple[str, list[int]]:
    """The text with whitespace runs collapsed, plus a map back to real offsets.

    Without the map a whitespace-tolerant match could say *whether* a quote is
    present but not *where*, and a citation needs where.
    """
    flat: list[str] = []
    offsets: list[int] = []
    in_space = False
    for index, character in enumerate(text):
        if character.isspace():
            if not in_space:
                flat.append(" ")
                offsets.append(index)
                in_space = True
            continue
        in_space = False
        flat.append(character)
        offsets.append(index)
    return "".join(flat), offsets


def _split(text: str, *, max_tokens: int) -> list[_Piece]:
    """Paragraphs, falling back to sentences for any paragraph too big alone."""
    pieces: list[_Piece] = []
    for paragraph in _spans(text, _PARAGRAPH):
        if not paragraph.text.strip():
            continue
        if approx_tokens(paragraph.text) <= max_tokens:
            pieces.append(paragraph)
            continue
        pieces += [
            sentence
            for sentence in _spans(paragraph.text, _SENTENCE_END, offset=paragraph.start)
            if sentence.text.strip()
        ]
    return pieces


def _spans(text: str, pattern: re.Pattern[str], *, offset: int = 0) -> list[_Piece]:
    """Split on a pattern, keeping each piece's offset in the original text."""
    pieces: list[_Piece] = []
    position = 0
    for match in pattern.finditer(text):
        pieces.append(_Piece(offset + position, text[position : match.start()]))
        position = match.end()
    pieces.append(_Piece(offset + position, text[position:]))
    return pieces


def _tail(pieces: Sequence[_Piece], overlap_tokens: int) -> list[_Piece]:
    """The last whole pieces worth about `overlap_tokens`, to carry forward.

    Whole pieces, so the overlap is readable prose rather than a sentence cut in
    half — the point of carrying it is that a model can use it.
    """
    if overlap_tokens <= 0:
        return []
    carried: list[_Piece] = []
    for piece in reversed(pieces):
        if carried and approx_tokens(_joined([piece, *carried])) > overlap_tokens:
            break
        carried.insert(0, piece)
    # Never carry the whole chunk forward: the next chunk would begin where this
    # one did and the packing would not advance. A consequence worth knowing: when
    # a chunk is a single paragraph already at the budget, there is nothing to
    # carry, so neighbouring chunks do not overlap at all. Overlap is a property
    # of prose written in paragraphs smaller than the budget.
    return carried if len(carried) < len(pieces) else carried[1:]


def _joined(pieces: Sequence[_Piece]) -> str:
    return "\n\n".join(piece.text.strip() for piece in pieces)


def _as_chunk(text: str, pieces: Sequence[_Piece], *, doc: str, index: int) -> Chunk:
    """A chunk spanning `pieces`, **sliced from the original document**.

    Sliced rather than re-joined from the pieces, so an offset into the chunk is an
    offset into the document plus one constant. Re-joining would be tidier to read
    and would make every span after the first paragraph wrong by however much
    whitespace the join did not reproduce — which is the sort of bug that shows up
    as a citation quoting the right words from the wrong place.
    """
    start = pieces[0].start
    end = pieces[-1].start + len(pieces[-1].text)
    return Chunk(doc=doc, index=index, start=start, text=text[start:end])
