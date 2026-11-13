"""Phase 8 metrics with standard denominators, independent of Phase 6's scores."""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass

from tests.evals.memory_cases import AbilityCase


def percentile(values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile (including singleton and exact integer ranks)."""
    if not values or not 0 < p <= 1:
        raise ValueError("percentile needs observations and 0 < p <= 1")
    return sorted(values)[math.ceil(p * len(values)) - 1]


def _unique_gains(ranked: Sequence[str], gold: Mapping[str, int]) -> list[int]:
    seen: set[str] = set()
    gains = []
    for item in ranked:
        gains.append(gold.get(item, 0) if item not in seen else 0)
        seen.add(item)
    return gains


@dataclass(frozen=True)
class RankingScore:
    precision_at_5: float
    recall_at_10: float
    ndcg_at_10: float
    mrr: float
    precision_at_5_ceiling: float


def ranking_score(ranked: Sequence[str], gold: Mapping[str, int]) -> RankingScore | None:
    """Empty-gold questions are abstention cases, excluded from ranking means.

    A missing returned slot is a miss. A repeated ID receives credit only once
    while still consuming a rank. MRR is bounded at the supplied ranking length.
    """
    if not gold:
        return None
    if any(grade not in (1, 2) for grade in gold.values()):
        raise ValueError("gold grades must be 1 or 2")
    grades = _unique_gains(ranked, gold)

    def dcg(values: Sequence[int]) -> float:
        return float(sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(values)))

    return RankingScore(
        precision_at_5=sum(g > 0 for g in grades[:5]) / 5,
        recall_at_10=sum(g > 0 for g in grades[:10]) / len(gold),
        ndcg_at_10=dcg(grades[:10]) / dcg(sorted(gold.values(), reverse=True)[:10]),
        mrr=next((1 / (i + 1) for i, grade in enumerate(grades) if grade), 0.0),
        precision_at_5_ceiling=min(5, len(gold)) / 5,
    )


def mean_rankings(scores: Sequence[RankingScore]) -> dict[str, float | int | None]:
    keys = tuple(RankingScore.__dataclass_fields__)
    return {
        "count": len(scores),
        **{
            key: statistics.mean(asdict(score)[key] for score in scores) if scores else None
            for key in keys
        },
    }


def normalise_answer(value: str) -> str:
    """Whitespace/case only: preserve numbers, dates, negation and identifiers."""
    return " ".join(value.casefold().split())


def exact_answer_correct(
    case: AbilityCase,
    answer: str | None,
    citations: Sequence[str],
    available: Sequence[str],
    *,
    error: str | None = None,
) -> bool:
    """Strict reference match + grounded citations, never an LLM judge score.

    No output/error is not abstention. An explicit JSON null with no citations
    is abstention. Paraphrases may be correct but fail this deliberately strict
    provisional metric; Phase 8.3 adds a calibrated semantic judge separately.
    """
    if error is not None or not set(citations).issubset(available):
        return False
    if case.answer is None:
        return answer is None and not citations
    return (
        answer is not None
        and normalise_answer(answer) == normalise_answer(case.answer)
        and set(case.evidence).issubset(citations)
    )
