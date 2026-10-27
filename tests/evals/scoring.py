"""Scoring extraction against hand labels.

The scoring rules are decisions, not arithmetic, so each one is written down:

* **Entities are matched on identity, not on classification.** "Did it find the
  labour ministry" and "did it call the labour ministry a regulation" are two
  different questions, and conflating them produces a number that cannot be acted
  on — a drop could mean either. Identification is the P/R/F1; type accuracy is
  reported beside it, over the entities that were found.
* **Matching is by normalised name or by any accepted alias**, because "the labour
  ministry" and "Labour ministry" are the same regulator and scoring the
  difference would measure spelling. The aliases are part of the gold label, so
  what counts as the same thing is my judgement, written down and reviewable.
* **`competes_with` is symmetric, everything else is directed.** A competes B is
  B competes A; A regulates B is emphatically not B regulates A. Treating all
  edges as directed would fail a correct extraction half the time, and treating
  them all as symmetric would let a backwards `regulates` pass.
* **Rules are scored as coverage of kinds, not as text.** Two correct phrasings of
  a price floor are one rule, and demanding a particular sentence would measure
  wording. What matters downstream is whether the referee got a pricing rule at
  all.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.domain.world import normalise

#: Relationship types where direction carries no information.
SYMMETRIC = frozenset({"competes_with"})


@dataclass(frozen=True, slots=True)
class Score:
    """Precision, recall and F1 over one set of predictions."""

    found: int
    expected: int
    correct: int

    @property
    def precision(self) -> float:
        return self.correct / self.found if self.found else 0.0

    @property
    def recall(self) -> float:
        return self.correct / self.expected if self.expected else 1.0

    @property
    def f1(self) -> float:
        total = self.precision + self.recall
        return 2 * self.precision * self.recall / total if total else 0.0

    def __str__(self) -> str:
        return (
            f"P {self.precision:.2f} R {self.recall:.2f} F1 {self.f1:.2f} "
            f"({self.correct}/{self.expected} found, {self.found} predicted)"
        )


@dataclass(frozen=True, slots=True)
class EntityScore:
    """Identification and classification, kept apart on purpose."""

    identification: Score
    #: Of the entities correctly identified, how many also got the type right.
    type_accuracy: float
    #: Gold entities nothing matched, and predictions matching no gold entity.
    missed: tuple[str, ...]
    spurious: tuple[str, ...]


def _keys(name: str, aliases: Iterable[str] = ()) -> frozenset[str]:
    """Every normalised spelling that counts as this thing."""
    return frozenset(normalise(value) for value in (name, *aliases) if normalise(value))


def score_entities(
    predicted: Sequence[Mapping[str, Any]], gold: Sequence[Mapping[str, Any]]
) -> EntityScore:
    """Match predictions to gold labels by name or alias, one to one.

    Greedy and first-come, which is safe here because the gold labels within a
    scenario are distinct things: no prediction can legitimately match two of
    them. A prediction's own aliases count too, since resolution folds spellings
    into them and the fold is the pipeline working, not an error.
    """
    remaining = list(gold)
    matched: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    spurious: list[str] = []

    for item in predicted:
        names = _keys(str(item["name"]), [str(alias) for alias in item.get("aliases") or ()])
        hit = next(
            (
                entry
                for entry in remaining
                if names & _keys(str(entry["name"]), entry.get("aliases") or ())
            ),
            None,
        )
        if hit is None:
            spurious.append(str(item["name"]))
        else:
            remaining.remove(hit)
            matched.append((item, hit))

    correct_types = sum(1 for item, entry in matched if item.get("type") == entry.get("type"))
    return EntityScore(
        identification=Score(found=len(predicted), expected=len(gold), correct=len(matched)),
        type_accuracy=correct_types / len(matched) if matched else 0.0,
        missed=tuple(str(entry["name"]) for entry in remaining),
        spurious=tuple(spurious),
    )


def score_relations(
    predicted: Sequence[Mapping[str, Any]],
    gold: Sequence[Mapping[str, Any]],
    *,
    entity_keys: Mapping[str, frozenset[str]] | None = None,
) -> Score:
    """Score edges, resolving endpoint names through the entities' own aliases.

    An edge between two correctly identified entities should not be marked wrong
    because resolution renamed an endpoint to the spelling it kept, so endpoints
    are compared through the same alias sets the entity scoring used.

    A gold edge may name **alternative endpoints**, and that is not leniency: a
    regulation that says "payroll data must stay in India" binds the entrant, the
    incumbent and arguably the market, and which of those an extractor picks as
    the object is a modelling choice rather than a correctness one. Pinning one
    would score my arbitrary preference. `competes_with` gets no such latitude,
    because who competes with whom is a fact about the text.
    """
    lookup = entity_keys or {}

    def canonical(name: str) -> str:
        key = normalise(name)
        for gold_name, keys in lookup.items():
            if key in keys:
                return normalise(gold_name)
        return key

    found = {
        (canonical(str(edge["source"])), str(edge["type"]), canonical(str(edge["target"])))
        for edge in predicted
    }
    matched: set[tuple[str, str, str]] = set()
    correct = 0
    for entry in gold:
        sources = {normalise(name) for name in _either(entry, "source", "sources")}
        targets = {normalise(name) for name in _either(entry, "target", "targets")}
        kind = str(entry["type"])
        hits = {
            edge
            for edge in found - matched
            if edge[1] == kind
            and (
                (edge[0] in sources and edge[2] in targets)
                or (kind in SYMMETRIC and edge[0] in targets and edge[2] in sources)
            )
        }
        if hits:
            correct += 1
            # One predicted edge satisfies one gold edge: without this a model
            # that named every variant would score every variant as correct.
            matched.add(sorted(hits)[0])
    return Score(found=len(found), expected=len(gold), correct=correct)


def _either(entry: Mapping[str, Any], single: str, plural: str) -> list[str]:
    """One endpoint or several, so a gold label can say "any of these"."""
    if plural in entry:
        return [str(name) for name in entry[plural]]
    return [str(entry[single])]


def rule_coverage(predicted: Sequence[Mapping[str, Any]], kinds: Sequence[str]) -> float:
    """What fraction of the expected rule *kinds* appeared at all.

    Coverage rather than P/R: a scenario that states a price floor and a capacity
    limit should produce rules of those kinds, and a model that also derives a
    sensible diffusion rule has not made a mistake.
    """
    if not kinds:
        return 1.0
    produced = {str(rule["kind"]) for rule in predicted}
    return len(produced & set(kinds)) / len(set(kinds))


def alias_index(gold: Sequence[Mapping[str, Any]]) -> dict[str, frozenset[str]]:
    """Gold name to every spelling that counts as it, for endpoint resolution."""
    return {
        str(entry["name"]): _keys(str(entry["name"]), entry.get("aliases") or ()) for entry in gold
    }


def micro_average(scores: Iterable[Score]) -> Score:
    """Pooled counts rather than a mean of F1s.

    A mean of per-scenario F1s lets a two-entity scenario outvote a ten-entity
    one; pooling counts weights each decision equally, which is what a gate on
    "does extraction work" should measure.
    """
    pooled = list(scores)
    return Score(
        found=sum(score.found for score in pooled),
        expected=sum(score.expected for score in pooled),
        correct=sum(score.correct for score in pooled),
    )
