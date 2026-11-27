"""Small, deterministic behavioral statistics; no inferred semantic labels."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from math import isfinite, log2, sqrt
from random import Random
from typing import NotRequired, TypedDict


def distribution(values: Sequence[str], labels: Sequence[str]) -> list[float]:
    if not values or not labels or len(set(labels)) != len(labels):
        raise ValueError("nonempty observations and unique labels required")
    if set(values) - set(labels):
        raise ValueError("an observation has no declared category")
    counts = Counter(values)
    return [counts[label] / len(values) for label in labels]


def js_distance(a: Sequence[float], b: Sequence[float]) -> float:
    """Square root Jensen-Shannon divergence, base two, bounded by one."""
    if len(a) != len(b) or not a:
        raise ValueError("equal nonempty vectors required")
    if (
        any(not isfinite(v) or v < 0 for v in (*a, *b))
        or abs(sum(a) - 1) > 1e-8
        or abs(sum(b) - 1) > 1e-8
    ):
        raise ValueError("vectors must be probability distributions")
    middle = [(x + y) / 2 for x, y in zip(a, b, strict=True)]
    divergence = sum(x * log2(x / m) if x else 0 for x, m in zip(a, middle, strict=True))
    divergence += sum(x * log2(x / m) if x else 0 for x, m in zip(b, middle, strict=True))
    return sqrt(max(0, divergence / 2))


class PermutationResult(TypedDict):
    distance: float
    p: float
    draws: int
    exact: bool


def paired_permutation(
    a: Sequence[str],
    b: Sequence[str],
    labels: Sequence[str],
    *,
    seed: int = 91,
    draws: int = 1999,
) -> PermutationResult:
    """Within-case swaps; enumerate small designs, Monte Carlo +1 otherwise."""
    if len(a) != len(b) or not a or draws < 1:
        raise ValueError("matched nonempty observations and positive draws required")
    observed = js_distance(distribution(a, labels), distribution(b, labels))
    rng = Random(seed)
    exact = len(a) <= 12
    total = 2 ** len(a) if exact else draws
    exceed = 0
    for ordinal in range(total):
        left, right = [], []
        for index, (x, y) in enumerate(zip(a, b, strict=True)):
            keep = (ordinal >> index) & 1 if exact else rng.getrandbits(1)
            x, y = (x, y) if keep else (y, x)
            left.append(x)
            right.append(y)
        exceed += (
            js_distance(distribution(left, labels), distribution(right, labels)) >= observed - 1e-12
        )
    return {
        "distance": observed,
        "p": exceed / total if exact else (exceed + 1) / (total + 1),
        "draws": total,
        "exact": exact,
    }


def holm(p_values: Sequence[float], *, alpha: float = 0.05) -> list[bool]:
    if any(not 0 <= p <= 1 for p in p_values) or not 0 < alpha < 1:
        raise ValueError("invalid p value or alpha")
    rejected = [False] * len(p_values)
    for rank, index in enumerate(sorted(range(len(p_values)), key=lambda i: p_values[i])):
        if p_values[index] > alpha / (len(p_values) - rank):
            break
        rejected[index] = True
    return rejected


class ClusterResult(TypedDict):
    assignments: list[int]
    medoids: list[int]
    groups: list[list[int]]
    archetype_adjusted_rand: NotRequired[float]


def medoid_clusters(vectors: Sequence[Sequence[float]], *, k: int) -> ClusterResult:
    """Deterministic agglomeration to k groups; representative minimizes within-group distance."""
    if not vectors or not 1 <= k <= len(vectors):
        raise ValueError("k must be between one and population size")
    distances = [[js_distance(a, b) for b in vectors] for a in vectors]
    groups = [[i] for i in range(len(vectors))]
    while len(groups) > k:
        _, a, b = min(
            (
                sum(distances[x][y] for x in groups[i] for y in groups[j])
                / (len(groups[i]) * len(groups[j])),
                i,
                j,
            )
            for i in range(len(groups))
            for j in range(i + 1, len(groups))
        )
        groups[a] = sorted([*groups[a], *groups[b]])
        del groups[b]
    assignments = [0] * len(vectors)
    medoids = []
    for cluster, members in enumerate(groups):
        medoids.append(min(members, key=lambda i: (sum(distances[i][j] for j in members), i)))
        for i in members:
            assignments[i] = cluster
    return {"assignments": assignments, "medoids": medoids, "groups": groups}


def omnibus(
    observations: Sequence[Sequence[str]],
    labels: Sequence[str],
    *,
    seed: int = 91,
    draws: int = 1999,
) -> dict[str, float]:
    """Scenario-stratified population heterogeneity; not proof every pair differs."""
    if len(observations) < 2 or not observations[0] or draws < 1:
        raise ValueError("at least two populated personas and positive draws required")
    width = len(observations[0])
    if any(len(row) != width for row in observations):
        raise ValueError("every persona must see the same scenarios")

    def entropy(values: Sequence[float]) -> float:
        return -sum(v * log2(v) for v in values if v)

    def statistic(rows: Sequence[Sequence[str]]) -> float:
        pooled = distribution([v for row in rows for v in row], labels)
        return entropy(pooled) - sum(entropy(distribution(row, labels)) for row in rows) / len(rows)

    observed = statistic(observations)
    rng = Random(seed)
    exceed = 0
    for _ in range(draws):
        columns = [list(column) for column in zip(*observations, strict=True)]
        for column in columns:
            rng.shuffle(column)
        permuted = list(zip(*columns, strict=True))
        exceed += statistic(permuted) >= observed - 1e-12
    return {"js_divergence": max(0.0, observed), "p": (exceed + 1) / (draws + 1)}


def adjusted_rand(labels: Sequence[str], clusters: Sequence[int]) -> float:
    """Chance-adjusted agreement of two partitions, independent of cluster names."""
    if len(labels) != len(clusters) or len(labels) < 2:
        raise ValueError("two equal partitions of at least two items required")

    def pairs(count: int) -> float:
        return count * (count - 1) / 2

    cells = Counter(zip(labels, clusters, strict=True))
    observed = sum(pairs(n) for n in cells.values())
    left = sum(pairs(n) for n in Counter(labels).values())
    right = sum(pairs(n) for n in Counter(clusters).values())
    expected = left * right / pairs(len(labels))
    upper = (left + right) / 2
    return (
        1.0
        if upper == expected and observed == upper
        else 0.0
        if upper == expected
        else (observed - expected) / (upper - expected)
    )
