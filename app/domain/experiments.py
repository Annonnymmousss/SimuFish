"""Paired repeat plans and descriptive, explicitly finite-sample summaries."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.domain.broadcast import Value
from app.domain.halting import ExecutionReport, metric_vector
from app.domain.semantic import SemanticBatch

VALIDITY_CAVEAT = (
    "Simulated mechanisms do not establish validity for real populations or bridge the "
    "micro-to-macro validity gap. Seeds and matching settings do not guarantee deterministic "
    "provider responses. Observed ranges are descriptive, not confidence intervals."
)


def repeat_seeds(seed: int, repeats: int) -> tuple[int, ...]:
    if seed < 0 or not 1 <= repeats <= 10:
        raise ValueError("seed must be nonnegative and repeats within 1..10")
    seeds = [seed]
    salt = 0
    while len(seeds) < repeats:
        candidate = int.from_bytes(
            hashlib.sha256(f"repeat-v1:{seed}:{salt}".encode()).digest()[:4], "big"
        ) % (2**31)
        salt += 1
        if candidate not in seeds:
            seeds.append(candidate)
    return tuple(seeds)


def persona_seed(seed: int, agent_id: str, round_number: int) -> int:
    # Length framing prevents delimiter-containing agent IDs from aliasing.
    identity = f"persona-v2:{seed}:{len(agent_id)}:{agent_id}:{round_number}"
    return int.from_bytes(hashlib.sha256(identity.encode()).digest()[:4], "big") % (2**31)


class RepeatMember(Value):
    run_id: UUID
    seed: int
    config_hash: str


class RepeatGroup(Value):
    id: UUID
    paired_with: UUID | None = None
    kind: Literal["repeats", "baseline", "intervention"]
    declared_paths: tuple[str, ...] = ()
    semantic_seed: tuple[SemanticBatch, ...] = ()
    members: tuple[RepeatMember, ...] = Field(min_length=1, max_length=10)


class Summary(Value):
    samples: int
    expected: int
    mean: Decimal
    sample_stddev: Decimal | None
    minimum: Decimal
    maximum: Decimal


def summarize(values: Sequence[Decimal], expected: int) -> Summary:
    if not values or len(values) > expected:
        raise ValueError("summary needs observed samples within its expected count")
    mean = sum(values, Decimal(0)) / len(values)
    stddev = (
        (sum(((v - mean) ** 2 for v in values), Decimal(0)) / (len(values) - 1)).sqrt()
        if len(values) > 1
        else None
    )
    return Summary(
        samples=len(values),
        expected=expected,
        mean=mean,
        sample_stddev=stddev,
        minimum=min(values),
        maximum=max(values),
    )


class MetricRound(Value):
    round_number: int
    metrics: dict[str, Summary]


class NoiseBand(Value):
    round_number: int
    metric: str
    samples: int
    lower: Decimal
    upper: Decimal
    method: Literal["observed_max_absolute_paired_delta"] = "observed_max_absolute_paired_delta"


class RepeatStatus(Value):
    run_id: UUID
    seed: int
    status: str
    reason: str | None
    reached_round: int


class RepeatResults(Value):
    group: RepeatGroup
    complete: bool
    comparison_ready: bool
    issues: tuple[str, ...]
    statuses: tuple[RepeatStatus, ...]
    series: tuple[MetricRound, ...]
    paired_deltas: tuple[MetricRound, ...] = ()
    noise_bands: tuple[NoiseBand, ...] = ()
    execution_modes: tuple[str, ...] = ()
    caveat: str = VALIDITY_CAVEAT + " Cache replays do not measure fresh provider variability."


def observations(report: ExecutionReport) -> dict[int, dict[str, Decimal]]:
    result: dict[int, dict[str, Decimal]] = {}
    for receipt in report.trace:
        snapshot = receipt.snapshot
        values = metric_vector(snapshot)
        for name, value in snapshot.metrics.model_dump().items():
            if isinstance(value, int):
                values[f"metric:{name}"] = Decimal(value)
        result[snapshot.result.round_number] = values
    return result


def aggregate(observed: Sequence[dict[int, dict[str, Decimal]]]) -> tuple[MetricRound, ...]:
    rounds = sorted({r for sample in observed for r in sample})
    # A missing coordinate in an observed round is zero (e.g. no buys). A missing
    # whole round is missing data and must never be imputed as a zero observation.
    keys = sorted({key for sample in observed for vector in sample.values() for key in vector})
    return tuple(
        MetricRound(
            round_number=r,
            metrics={
                key: summarize(
                    [sample[r].get(key, Decimal(0)) for sample in observed if r in sample],
                    len(observed),
                )
                for key in keys
            },
        )
        for r in rounds
    )


def paired_observations(
    left: Sequence[dict[int, dict[str, Decimal]]],
    right: Sequence[dict[int, dict[str, Decimal]]],
) -> list[dict[int, dict[str, Decimal]]]:
    return [
        {
            r: {
                key: b[r].get(key, Decimal(0)) - a[r].get(key, Decimal(0))
                for key in a[r].keys() | b[r].keys()
            }
            for r in a.keys() & b.keys()
        }
        for a, b in zip(left, right, strict=True)
    ]


def noise_bands(series: Sequence[MetricRound]) -> tuple[NoiseBand, ...]:
    return tuple(
        NoiseBand(
            round_number=point.round_number,
            metric=key,
            samples=value.samples,
            lower=-max(abs(value.minimum), abs(value.maximum)),
            upper=max(abs(value.minimum), abs(value.maximum)),
        )
        for point in series
        for key, value in point.metrics.items()
        if value.samples == value.expected and value.samples >= 2
    )
