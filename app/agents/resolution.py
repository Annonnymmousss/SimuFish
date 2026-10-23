"""Entity resolution: deciding when two extracted names are one thing.

```
normalise ──▶ block ──▶ guard ──▶ embed ──▶ merge
  exact       cheap      cheap     costly    union
  folds      candidate   type +    cosine    by group
             pairs       tokens
```

Four stages, cheapest first, each one allowed to say "no" so the next never runs.
That ordering is the whole design: embedding is the only step with a real cost, so
nothing reaches it that a string comparison could already have settled.

**Normalise** folds the names that are the same string once case, punctuation and
legal suffixes are gone — `Acme Inc.`, `ACME`, `Acme Corporation`. This needs no
model and is exact, so it runs first and always, including when there is no
embedder at all.

**Block** is the step that keeps this from being quadratic. Only entities sharing
a token are compared, so a thirty-entity world compares a handful of pairs rather
than four hundred and thirty-five. Blocking is a recall-for-cost trade and the
cost of getting it wrong is silent: a pair that lands in no common block is never
compared, so it can never be merged, and nothing reports that it was not. The key
here is *any shared word*, which is loose — deliberately, because the alternative
failure is invisible.

**Guard** applies the two things that are cheap and decisive: the types must
match (a company is not its product, whatever the names suggest), and one name's
words must contain the other's. The second is there because measurement said a
similarity threshold could not stand alone — see `names_may_be_one_entity`.

**Embed** confirms what survives. Cosine over the names only: adding the summaries
was measured and made things *worse*, because extraction writes formulaic
summaries and two unrelated companies described as "takes part in this market"
look alike to an embedding model.

**Merge** is transitive. If A folds into B and B into C, all three are one entity,
so the groups are built with a union-find rather than pairwise — otherwise the
result would depend on the order the pairs happened to be compared in.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.core.logging import get_logger
from app.domain.world import (
    Entity,
    MergeRecord,
    names_may_be_one_entity,
    normalise,
    tokens,
)
from app.memory.embeddings import Embedder

_log = get_logger("app.agents.resolution")

#: Above this cosine, two names that already passed the guards are one entity.
#: Chosen from measurement rather than taste: with containment required, genuine
#: duplicates measured 0.773-0.970 and the nearest false pair that *passes the
#: guards* sits well below. See `docs/notes/04-*` for the table.
DEFAULT_THRESHOLD = 0.75


@dataclass(frozen=True, slots=True)
class Resolution:
    """The resolved entities, and an account of every decision taken."""

    entities: list[Entity]
    merges: list[MergeRecord] = field(default_factory=list)
    #: Pairs the guards let through that the embedder then refused, with scores.
    #: Kept because "what did it nearly merge" is the question asked of a
    #: resolution step that got something wrong.
    rejected: list[tuple[str, str, float]] = field(default_factory=list)

    @property
    def folded(self) -> int:
        return sum(len(record.folded) for record in self.merges)


async def resolve(
    entities: Sequence[Entity],
    *,
    embedder: Embedder | None = None,
    threshold: float = DEFAULT_THRESHOLD,
) -> Resolution:
    """Fold the entities that are the same thing, and say why each fold happened."""
    exact, records = _fold_normalised(entities)
    if embedder is None or len(exact) < 2:
        return Resolution(entities=exact, merges=records)

    pairs = _candidates(exact)
    if not pairs:
        return Resolution(entities=exact, merges=records)

    vectors = dict(
        zip(
            [entity.name for entity in exact],
            await embedder.embed([entity.name for entity in exact]),
            strict=True,
        )
    )
    accepted: list[tuple[int, int, float]] = []
    rejected: list[tuple[str, str, float]] = []
    for left, right in pairs:
        score = _cosine(vectors[exact[left].name], vectors[exact[right].name])
        if score >= threshold:
            accepted.append((left, right, score))
        else:
            rejected.append((exact[left].name, exact[right].name, score))

    resolved, embedded = _fold_groups(exact, accepted)
    _log.info(
        "world.entities_resolved",
        before=len(entities),
        after=len(resolved),
        compared=len(pairs),
        merged_by_name=len(records),
        merged_by_embedding=len(embedded),
        threshold=threshold,
    )
    return Resolution(entities=resolved, merges=[*records, *embedded], rejected=rejected)


# --------------------------------------------------------------- stage one: names


def _fold_normalised(entities: Sequence[Entity]) -> tuple[list[Entity], list[MergeRecord]]:
    """Fold entities whose names are identical once normalised.

    Exact, free and therefore unconditional. The survivor is the most confident
    spelling; the rest become its aliases, so the review screen can show what was
    folded and a human can put it back.
    """
    # Keyed by name *and* type. A company and its product can carry the same
    # name, and folding them loses one of them. The type guard lived only in the
    # embedding stage, which this one runs before — a test caught the gap.
    groups: dict[tuple[str, str], list[Entity]] = {}
    for entity in entities:
        groups.setdefault((normalise(entity.name), entity.type), []).append(entity)

    resolved: list[Entity] = []
    records: list[MergeRecord] = []
    for group in groups.values():
        survivor, folded = _survivor(group)
        resolved.append(survivor)
        # Only recorded when a *different* spelling was folded. Overlapping chunks
        # mean the same name arrives twice on most builds, and that is two
        # citations for one entity rather than a decision to be reviewed —
        # recording it would bury the real merges in noise.
        if renamed := [entity for entity in folded if entity.name != survivor.name]:
            records.append(
                MergeRecord(survivor=survivor.name, folded=tuple(renamed), rule="normalised")
            )
    return resolved, records


# ------------------------------------------------------ stage two: cheap candidates


def _candidates(entities: Sequence[Entity]) -> list[tuple[int, int]]:
    """Index pairs worth embedding: same type, a shared word, and containment.

    The blocking index is built once per token rather than by walking every pair,
    so the work is proportional to how much the names actually overlap.
    """
    blocks: dict[str, list[int]] = {}
    for index, entity in enumerate(entities):
        for token in tokens(entity.name):
            blocks.setdefault(token, []).append(index)

    pairs: set[tuple[int, int]] = set()
    for block in blocks.values():
        for position, left in enumerate(block):
            for right in block[position + 1 :]:
                if _may_merge(entities[left], entities[right]):
                    pairs.add((left, right))
    return sorted(pairs)


def _may_merge(left: Entity, right: Entity) -> bool:
    """The guards. Cheap, and each one rules out a whole class of false merge."""
    if left.type != right.type:
        # "Acme HR" the company and "Acme HR" the product are two rows that
        # happen to share a name, and merging them loses one of them.
        return False
    return names_may_be_one_entity(left.name, right.name)


# -------------------------------------------------- stage three: grouping the pairs


def _fold_groups(
    entities: Sequence[Entity], accepted: Sequence[tuple[int, int, float]]
) -> tuple[list[Entity], list[MergeRecord]]:
    """Union the accepted pairs into groups, then fold each group.

    Union-find rather than pairwise folding: merging is transitive, and doing it
    pairwise would make the outcome depend on the order the pairs came in.
    """
    parent = list(range(len(entities)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left, right, _ in accepted:
        first, second = root(left), root(right)
        if first != second:
            parent[second] = first

    # Scored after every union, not during: a root changes as the group grows, so
    # a score recorded against the root at the time would end up on the wrong
    # group. The number shown is the group's *weakest* link, because that is the
    # one a reviewer should be asked to agree with.
    weakest: dict[int, float] = {}
    for left, _, score in accepted:
        group = root(left)
        weakest[group] = min(weakest.get(group, score), score)

    grouped: dict[int, list[int]] = {}
    for index in range(len(entities)):
        grouped.setdefault(root(index), []).append(index)

    resolved: list[Entity] = []
    records: list[MergeRecord] = []
    # Ordered by first appearance, so the result does not depend on dict ordering.
    for indexes in sorted(grouped.values(), key=lambda members: members[0]):
        survivor, folded = _survivor([entities[index] for index in indexes])
        resolved.append(survivor)
        if folded:
            records.append(
                MergeRecord(
                    survivor=survivor.name,
                    folded=tuple(folded),
                    rule="embedded",
                    similarity=round(weakest[root(indexes[0])], 4),
                )
            )
    return resolved, records


def _survivor(group: Sequence[Entity]) -> tuple[Entity, list[Entity]]:
    """The most confident spelling, carrying everyone's aliases and citations.

    All the aliases *and* all the provenance: two mentions of one company are two
    pieces of evidence for it, and a merge that kept one would throw a citation
    away. The spans are absolute, so each still yields its own words even though
    the survivor keeps only its own `evidence` string.
    """
    if len(group) == 1:
        return group[0], []
    best, *rest = sorted(group, key=lambda entity: (-entity.confidence, entity.name))
    # Excluding the survivor's own name, which is not an alias of itself. Two
    # chunks finding the same company under the same spelling land here, and a
    # live build showed the entity listing its own name among its aliases.
    aliases = tuple(
        name
        for name in dict.fromkeys(
            [
                *best.aliases,
                *(other.name for other in rest),
                *(alias for other in rest for alias in other.aliases),
            ]
        )
        if name != best.name
    )
    provenance = tuple(
        dict.fromkeys(span for entity in [best, *rest] for span in entity.provenance)
    )
    return best.model_copy(update={"aliases": aliases, "provenance": provenance}), rest


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    size = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / size if size else 0.0
