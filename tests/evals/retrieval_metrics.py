"""Ranking metrics for the retrieval probes: P@k, Recall@k, nDCG@k.

Separated from the harness and tested on hand-worked examples, because a metric
is the one piece of an eval that nobody checks: a scorer that is quietly wrong
makes every row of 6.7's ablation table wrong in the same direction, and the
table would still look plausible. The tests in
`tests/unit/test_retrieval_metrics.py` compute the expected values by hand.

Three choices worth stating:

* **Graded relevance for nDCG, binary for precision and recall.** A probe labels
  a direct answer `2` and useful context `1`. nDCG uses the grades, which is the
  point of having them — returning the current price and returning a price from
  eight rounds ago should not score the same. Precision and recall treat anything
  labelled as a hit, because "is this relevant at all" is the question they ask.

* **The ideal ranking is computed from the labels, not from a fixed ceiling.** A
  probe with two relevant memories cannot score better than 2/5 on P@5, and
  normalising against 5 would make such probes look like failures whatever a
  retriever did. nDCG's denominator is the best achievable ordering of the actual
  labels, so 1.0 means "could not have been ranked better".

* **A probe with no relevant memories scores 1.0 for precision, by definition.**
  `p14` asks what the agent knows about data residency before the announcement
  happened, and the correct answer is nothing. Returning nothing is perfect;
  returning anything is not. Treating that as 0/0 and skipping it would discard
  the only probe that tests the retriever's ability to say "I have nothing".
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import log2


@dataclass(frozen=True)
class ProbeScore:
    """One probe's result. `leaked` is a correctness failure, not a quality one."""

    probe_id: str
    precision_at_5: float
    recall_at_10: float
    ndcg_at_10: float
    returned: int
    leaked: tuple[str, ...] = ()

    @property
    def clean(self) -> bool:
        return not self.leaked


def precision_at_k(ranked: Sequence[str], relevant: Mapping[str, int], k: int = 5) -> float:
    """Of the top k returned, what fraction are relevant.

    Normalised by `min(k, len(relevant))` rather than by `k`: a probe with one
    relevant memory would otherwise be capped at 0.2 and look like a failure no
    matter how perfectly it was answered.
    """
    if not relevant:
        # Nothing is relevant, so returning nothing is the right answer.
        return 1.0 if not ranked else 0.0
    top = ranked[:k]
    hits = sum(1 for item in top if item in relevant)
    return hits / min(k, len(relevant))


def recall_at_k(ranked: Sequence[str], relevant: Mapping[str, int], k: int = 10) -> float:
    """Of everything relevant, what fraction made the top k."""
    if not relevant:
        return 1.0 if not ranked else 0.0
    found = sum(1 for item in ranked[:k] if item in relevant)
    return found / len(relevant)


def dcg(grades: Sequence[int]) -> float:
    """Discounted cumulative gain, with the standard `2**g - 1` gain.

    The exponential gain is what makes a `2` worth more than two `1`s, which is
    the behaviour the grades were introduced for: one direct answer beats a pile
    of context.
    """
    return sum((2**grade - 1) / log2(index + 2) for index, grade in enumerate(grades))


def ndcg_at_k(ranked: Sequence[str], relevant: Mapping[str, int], k: int = 10) -> float:
    """nDCG against the best ordering the labels allow."""
    if not relevant:
        return 1.0 if not ranked else 0.0
    got = dcg([relevant.get(item, 0) for item in ranked[:k]])
    ideal = dcg(sorted(relevant.values(), reverse=True)[:k])
    return got / ideal if ideal else 0.0


def score_probe(
    probe_id: str,
    ranked: Sequence[str],
    relevant: Mapping[str, int],
    forbidden: Sequence[str] = (),
) -> ProbeScore:
    """All three metrics, plus whether the retriever saw something it should not.

    `leaked` is kept separate from the metrics on purpose. A retrieval that
    returned a future memory has not scored badly, it has answered a different
    question — and averaging that into a precision figure would let a retriever
    trade correctness for a better-looking number.
    """
    return ProbeScore(
        probe_id=probe_id,
        precision_at_5=precision_at_k(ranked, relevant, 5),
        recall_at_10=recall_at_k(ranked, relevant, 10),
        ndcg_at_10=ndcg_at_k(ranked, relevant, 10),
        returned=len(ranked),
        leaked=tuple(item for item in ranked if item in set(forbidden)),
    )


@dataclass(frozen=True)
class Summary:
    """Means over a set of probes, plus the leak count."""

    probes: int
    precision_at_5: float
    recall_at_10: float
    ndcg_at_10: float
    leaks: int

    def row(self, label: str) -> str:
        """One line of 6.7's table."""
        return (
            f"| {label} | {self.precision_at_5:.3f} | {self.recall_at_10:.3f} | "
            f"{self.ndcg_at_10:.3f} | {self.leaks} |"
        )


def summarise(scores: Sequence[ProbeScore]) -> Summary:
    """Macro-averaged: every probe counts the same.

    Not micro-averaged, which would let the probes with the most labels dominate
    — and the broad "should I switch vendors" probe has six labels against the
    identifier probes' one, so micro-averaging would quietly make the hardest
    cases the least important.
    """
    if not scores:
        return Summary(0, 0.0, 0.0, 0.0, 0)
    count = len(scores)
    return Summary(
        probes=count,
        precision_at_5=sum(score.precision_at_5 for score in scores) / count,
        recall_at_10=sum(score.recall_at_10 for score in scores) / count,
        ndcg_at_10=sum(score.ndcg_at_10 for score in scores) / count,
        leaks=sum(len(score.leaked) for score in scores),
    )
