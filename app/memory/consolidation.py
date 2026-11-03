"""Consolidation: merging what is the same, compressing what is old.

An append-only memory grows without bound and gets *worse* as it grows, in two
distinct ways that need two distinct remedies:

* **The same fact arrives twice.** Two agents describe one event in nearly the
  same words; a replay writes a paraphrase the dedupe key does not catch; the
  write path's reconciliation chose `ADD` when `NOOP` was right. Retrieval then
  returns the same thing three times and the context budget pays for it three
  times. The remedy is a **merge**: one row survives, the others are superseded,
  and the survivor inherits the union of their source events so provenance is
  not lost.
* **Old rounds stay in full detail forever.** By round 20 the first eight rounds
  are forty rows that matter mainly as a trend. The remedy is **compaction**: one
  summary stands in for a window, and the originals are kept and linked —
  offloading, not deletion, because a question about round 3 must still be
  answerable and the summary cannot answer it.

**Neither remedy deletes anything.** That is the rule the whole memory layer is
built on: 5.1 gave memories two clocks so revision could close a row instead of
removing it, and the same applies here. A merged duplicate and a compacted
observation are both still on disk and still reachable through links.

**What `valid_to` means after a merge.** Setting it says "this row stopped being
this agent's record of this fact at round N" — which is also what invalidation
(7.3) says, and the two are told apart by the link kind: `merged_into` for a
duplicate, `contradicts` for a fact that turned out false. Without it a merged
duplicate would still be returned by an as-of query at the current round, since
that query filters on validity rather than on supersession, and consolidation
would reduce the row count while changing nothing about retrieval. The
alternative — a separate "superseded at" column — buys a distinction nothing
needs yet.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from uuid import UUID

#: Cosine distance below which two memories are treated as the same fact.
#: The roadmap asks for similarity > 0.95, which is this. 5.3 measured real
#: `bge-small` neighbours at 0.30 and unrelated pairs at 0.49, so 0.05 is far
#: inside "near-identical" — a paraphrase sits around 0.10-0.15 and is
#: deliberately *not* merged, because two differently-worded memories can carry
#: different detail and merging them would silently pick one.
DUPLICATE_DISTANCE = 0.05
#: Rounds kept in full detail. Older than this gets compacted. Eight of a
#: twenty-round run, so a compaction has something to compress by the time it
#: first runs and the recent half of the run is always intact.
DEFAULT_COMPACTION_WINDOW = 8
#: Fewest memories in a window worth compacting. Summarising three rows into one
#: costs a model call to save two rows.
MIN_COMPACTION_BATCH = 5


@dataclass(frozen=True)
class MergePlan:
    """One survivor and the duplicates it absorbs.

    A plan rather than an action, so the choice of survivor is testable without a
    database and auditable afterwards: `reason` is stored on the survivor.
    """

    survivor: UUID
    duplicates: tuple[UUID, ...]
    source_events: tuple[str, ...]
    reason: str

    @property
    def saved(self) -> int:
        return len(self.duplicates)


@dataclass(frozen=True)
class CompactionPlan:
    """A window of rounds to compress into one summary."""

    first_round: int
    last_round: int
    memory_ids: tuple[UUID, ...]
    source_events: tuple[str, ...]

    @property
    def size(self) -> int:
        return len(self.memory_ids)


@dataclass
class ConsolidationResult:
    merged: int = 0
    duplicates_closed: int = 0
    summaries_written: int = 0
    compacted: int = 0
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Candidate:
    """A memory as consolidation needs to see it."""

    id: UUID
    round: int
    importance: int
    kind: str
    text: str
    source_events: tuple[str, ...]


def plan_merges(
    pairs: Iterable[tuple[UUID, UUID, float]],
    candidates: Sequence[Candidate],
    *,
    threshold: float = DUPLICATE_DISTANCE,
) -> list[MergePlan]:
    """Group near-duplicate pairs into merges, one survivor each.

    Pairs come from the database, which can compare vectors far faster than
    Python can; grouping them is this function's job, and it is not quite
    transitive closure. Duplicates are grouped by union-find — the same structure
    Phase 4 used for entity resolution — because A≈B and B≈C should collapse to
    one memory even when A and C are a little further apart than the threshold.
    That is a deliberate acceptance of drift: at a distance of 0.05 a chain of
    three is still the same sentence three times.

    **The survivor is the highest-importance row, then the earliest.** Importance
    first because that is the score retrieval ranks on and the duplicates may
    have been scored differently; earliest as the tie-break because the first
    record of a fact is the one whose round is historically right, and keeping a
    later copy would move the fact forward in time.
    """
    by_id = {candidate.id: candidate for candidate in candidates}
    parent: dict[UUID, UUID] = {}

    def find(item: UUID) -> UUID:
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def union(left: UUID, right: UUID) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[left_root] = right_root

    for left, right, distance in pairs:
        if distance <= threshold and left in by_id and right in by_id:
            union(left, right)

    groups: dict[UUID, list[Candidate]] = {}
    for item in list(parent):
        groups.setdefault(find(item), []).append(by_id[item])

    plans = []
    for members in groups.values():
        if len(members) < 2:
            continue
        ordered = sorted(members, key=lambda item: (-item.importance, item.round, item.id))
        survivor, *duplicates = ordered
        events = {event for member in members for event in member.source_events}
        plans.append(
            MergePlan(
                survivor=survivor.id,
                duplicates=tuple(item.id for item in duplicates),
                source_events=tuple(sorted(events)),
                reason=(
                    f"merged {len(duplicates)} near-duplicate "
                    f"{'memory' if len(duplicates) == 1 else 'memories'} "
                    f"within {threshold} cosine distance"
                ),
            )
        )
    return sorted(plans, key=lambda plan: plan.survivor)


def plan_compaction(
    candidates: Sequence[Candidate],
    *,
    as_of_round: int,
    window: int = DEFAULT_COMPACTION_WINDOW,
    minimum: int = MIN_COMPACTION_BATCH,
) -> CompactionPlan | None:
    """The oldest rounds worth compressing, or `None` if there is no point.

    Only observations are compacted. A reflection is already a compression and
    summarising it would be a third-order statement with none of the depth
    accounting 7.1 built; a summary of summaries is the same problem. Beliefs are
    not memories of events at all.

    Returns `None` rather than an empty plan when the window holds too little,
    because "there was nothing to do" and "a compaction produced nothing" are
    different outcomes and the caller logs them differently.
    """
    cutoff = as_of_round - window
    eligible = [
        candidate
        for candidate in candidates
        if candidate.round <= cutoff and candidate.kind == "observation"
    ]
    if len(eligible) < minimum:
        return None
    ordered = sorted(eligible, key=lambda item: (item.round, item.id))
    events = {event for item in ordered for event in item.source_events}
    return CompactionPlan(
        first_round=ordered[0].round,
        last_round=ordered[-1].round,
        memory_ids=tuple(item.id for item in ordered),
        source_events=tuple(sorted(events)),
    )
