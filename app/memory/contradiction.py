"""Contradiction detection, scoped — and what invalidation does to the clocks.

5.4 already reconciles on write: it retrieves near neighbours and decides
`ADD / UPDATE / DELETE / NOOP`, closing the predecessor when it replaces one.
This is the sharper, narrower question underneath that — *are these two
statements about the same thing, and do they disagree?* — and it exists for two
reasons 5.4's framing does not cover.

**It is scoped, and that is the point.** The roadmap lists "contradiction
detection run on everything" as a pitfall, and it is the expensive mistake here:
a new memory is near-neighbour to a dozen others, and asking a model about each
pair is a dozen calls per observation. Worse, a model asked whether two unrelated
sentences contradict will sometimes say yes. So a candidate reaches the classifier
only if it **shares a subject** with the new memory, decided by the salient terms
6.5 already extracts — entity names and identifiers, the things resolution made
canonical. "Beta Payroll charges 900" and "Gamma HR charges 1,250" share no
subject and are never compared; "Beta Payroll charges 900" and "Beta Payroll
charges 1,100" are.

**It distinguishes `supports` from `unrelated`.** 5.4's four verbs collapse both
into `ADD`, which is the right *action* and loses information worth keeping: a
memory that corroborates another is evidence, and Phase 7.4's belief revision
weights confidence by how much evidence a claim has. So the classification is
recorded even when the action is the same.

**What invalidation does to the two clocks.** The predecessor's `valid_to` is set
to the round the contradiction arrived — not deleted, never deleted. That is the
whole reason 5.1 gave memories two clocks: `as_of(3)`, `as_of(7)` and `as_of(12)`
each return what the agent believed *then*, and a question about round 3 is not
answered with round 12's opinion. A `contradicts` link records which memory
retired which, so the history is reconstructable from the graph rather than from
a log.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from app.domain.memory import Memory
from app.memory.query import salient_terms

#: What one memory does to another.
#:
#: * `contradicts` — same subject, incompatible claim. The predecessor is retired.
#: * `supports` — same subject, compatible claim. Nothing is retired, and the
#:   corroboration is recorded because 7.4 weights confidence by evidence.
#: * `unrelated` — different subject, or the same subject with nothing in common.
Classification = Literal["contradicts", "supports", "unrelated"]

#: How close a candidate must be before it is even considered. Looser than
#: reconciliation's 0.35, because a contradiction can be worded quite differently
#: from the thing it contradicts — "900 is our floor" against "we went to 850" —
#: and the subject filter below is what keeps the candidate set small rather than
#: the distance.
CONTRADICTION_DISTANCE = 0.45
#: How many candidates reach the classifier, at most. A new memory contradicts
#: one held claim in practice; a cap keeps a dense corpus from turning one write
#: into fifteen model calls.
MAX_CANDIDATES = 4


@dataclass(frozen=True)
class Verdict:
    """One classification, with the reason stored for the inspector."""

    classification: Classification
    reason: str
    target_id: UUID | None = None


@dataclass(frozen=True)
class Invalidation:
    """A fact retired, as a record the UI timeline and the report can read.

    Emitted rather than only logged: PRD §7 wants `fact_invalidated` on the
    timeline, and "the price the agent believed changed at round 7" is one of the
    few things in a run a human can check at a glance. Persisting it is Phase 9's
    business; producing it is this layer's.
    """

    agent_id: str
    round: int
    retired_id: UUID
    retired_text: str
    successor_id: UUID
    successor_text: str
    reason: str

    @property
    def event_type(self) -> str:
        return "fact_invalidated"


class Classifier(Protocol):
    """Decides what a candidate memory does to a new one."""

    async def classify(self, candidate: str, incoming: str) -> Verdict: ...


def _subjects(text: str, entities: Sequence[str]) -> set[str]:
    """Salient terms that name a *thing*, not a value.

    6.5's extractor keeps anything with a digit, because `PR-4410` and `900` are
    both worth giving a keyword search. For subject scoping they are not alike at
    all: an invoice code names a thing, while a bare number is a *value* that two
    statements about entirely different subjects can share.

    This caught a real bug. "Beta Payroll charges 900 INR" and "Gamma HR charges
    900 INR" both contain `900`, so they shared a term and would have been sent
    to the classifier as possible contradictions — which is exactly the case this
    function exists to exclude, and the most dangerous one, since a model asked
    whether two near-identical sentences conflict will often say yes.

    The rule: a term is a subject if it contains a letter. `PR-4410` does,
    `1,100` does not.
    """
    return {
        term.casefold()
        for term in salient_terms(text, entities)
        if any(character.isalpha() for character in term)
    }


def shares_subject(incoming: str, candidate: str, entities: Sequence[str] = ()) -> bool:
    """Whether two statements are about the same thing, cheaply.

    The scoping the roadmap's pitfall is about: entity names and identifiers —
    the tokens Phase 4's resolution made canonical — so two memories share a
    subject when they name at least one thing in common.

    Deliberately not a similarity threshold. Two sentences about *different*
    vendors' prices are highly similar and must never be compared; two sentences
    about the same vendor can be worded very differently and must be. Similarity
    answers "are these alike"; the question here is "are these about the same
    thing", which is not the same question and has a different answer in exactly
    the cases that matter.

    Falls back to accepting the pair when neither statement names a subject: an
    agent's own nameless observation is rare, and refusing to check it would
    silently exempt a class of memory from invalidation.
    """
    incoming_subjects = _subjects(incoming, entities)
    candidate_subjects = _subjects(candidate, entities)
    if not incoming_subjects or not candidate_subjects:
        return True
    return bool(incoming_subjects & candidate_subjects)


def candidates_for_contradiction(
    incoming: str,
    neighbours: Sequence[tuple[Memory, float]],
    *,
    entities: Sequence[str] = (),
    distance: float = CONTRADICTION_DISTANCE,
    limit: int = MAX_CANDIDATES,
) -> list[Memory]:
    """The held memories worth asking a model about.

    Three filters, cheapest first — the same shape as Phase 4's entity
    resolution, for the same reason: nothing reaches the costly step that a
    string comparison could have settled.

    Reflections and summaries are excluded. A reflection is a conclusion, and a
    new observation that disagrees with a conclusion has not invalidated it —
    the conclusion was drawn from evidence that still exists, and retiring it
    would break the provenance chain 7.1 built. Contradiction applies to claims
    about the world, which is what observations are.
    """
    kept = []
    for memory, gap in neighbours:
        if gap > distance:
            continue
        if memory.kind not in ("observation", "belief"):
            continue
        if not shares_subject(incoming, memory.text, entities):
            continue
        kept.append(memory)
        if len(kept) >= limit:
            break
    return kept
