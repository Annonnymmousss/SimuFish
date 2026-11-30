"""Descriptive, calibrated trajectory differences; no LLM or causal inference."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Literal
from uuid import UUID

from app.domain.broadcast import Value
from app.domain.events import Event
from app.domain.experiments import VALIDITY_CAVEAT, MetricRound
from app.domain.referee import Resolution

Direction = Literal["increase", "decrease"]
ZERO = Decimal(0)


class MetricBreach(Value):
    metric: str
    delta: Decimal
    lower: Decimal
    upper: Decimal
    direction: Direction


class RoundDistance(Value):
    round_number: int
    distance: Decimal
    noise_radius: Decimal
    excess_distance: Decimal
    breaches: tuple[MetricBreach, ...]


class Detection(Value):
    first_round: int | None
    confirmed_round: int | None
    sustained_metrics: tuple[str, ...]
    rounds: tuple[RoundDistance, ...]


class RoundEvidence(Value):
    condition: Literal["control", "treatment"]
    run_id: UUID
    seed: int
    round_number: int
    events: tuple[Event, ...]
    actions: tuple[Resolution, ...]


class DivergenceReport(Value):
    group_id: UUID
    control_group_id: UUID
    baseline_group_id: UUID
    algorithm: Literal["coordinate_band_v1"] = "coordinate_band_v1"
    distance_metric: str = "Euclidean; scale=max(abs(control mean), noise half-width, 1)"
    rule: str = (
        "Same metric and direction strictly outside inclusive bands for two consecutive rounds."
    )
    interpretation: Literal[
        "within_observed_noise", "intervention_divergence", "baseline_instability"
    ]
    detection: Detection
    evidence: tuple[RoundEvidence, ...]
    config_hashes: dict[str, tuple[str, ...]]
    execution_modes: tuple[str, ...]
    caveat: str = (
        VALIDITY_CAVEAT + " Onset events/actions provide context, not proof of causation. "
        "A same-config breach indicates baseline instability. Cache replays do not measure "
        "fresh provider variability."
    )


def _index(series: Sequence[MetricRound]) -> dict[int, MetricRound]:
    result = {point.round_number: point for point in series}
    if (
        len(result) != len(series)
        or sorted(result) != list(range(1, len(result) + 1))
        or not result
    ):
        raise ValueError("Detection requires unique, consecutive observed rounds starting at one.")
    for point in series:
        if not point.metrics:
            raise ValueError("Detection requires an observed metric vector.")
        for value in point.metrics.values():
            if value.samples != value.expected or value.samples < 2:
                raise ValueError("Detection requires complete samples and at least two pairs.")
            if not all(v.is_finite() for v in (value.mean, value.minimum, value.maximum)):
                raise ValueError("Detection requires finite metrics.")
    return result


def detect_divergence(
    control: Sequence[MetricRound],
    deltas: Sequence[MetricRound],
    calibration: Sequence[MetricRound],
) -> Detection:
    """Use paired-delta calibration ranges, with explicit structural zeros.

    Calibration is a separate A-vs-A condition. A coordinate absent from all
    observed vectors is a structural zero, as in the repeat aggregator; a missing
    round is never zero. The box's circumscribed radius is diagnostic only.
    """
    controls, observed, noise = _index(control), _index(deltas), _index(calibration)
    if controls.keys() != observed.keys() or controls.keys() != noise.keys():
        raise ValueError("Detection and calibration must cover the same observed rounds.")
    counts = {
        v.expected
        for series in (control, deltas, calibration)
        for point in series
        for v in point.metrics.values()
    }
    if len(counts) != 1:
        raise ValueError("Calibration and treatment require the same repeat count.")
    keys = sorted(
        {
            key
            for series in (control, deltas, calibration)
            for point in series
            for key in point.metrics
        }
    )
    rounds = []
    first = confirmed = None
    sustained: tuple[str, ...] = ()
    previous: dict[str, Direction] = {}
    for r in sorted(controls):
        squared = radius = excess = ZERO
        breaches = []
        for key in keys:
            a, b, n = (
                controls[r].metrics.get(key),
                observed[r].metrics.get(key),
                noise[r].metrics.get(key),
            )
            delta = b.mean if b is not None else ZERO
            width = max(abs(n.minimum), abs(n.maximum)) if n is not None else ZERO
            scale = max(abs(a.mean) if a is not None else ZERO, width, Decimal(1))
            squared += (delta / scale) ** 2
            radius += (width / scale) ** 2
            overshoot = max(abs(delta) - width, ZERO)
            excess += (overshoot / scale) ** 2
            if overshoot > ZERO:
                breaches.append(
                    MetricBreach(
                        metric=key,
                        delta=delta,
                        lower=-width,
                        upper=width,
                        direction="increase" if delta > ZERO else "decrease",
                    )
                )
        current = {breach.metric: breach.direction for breach in breaches}
        matched = tuple(sorted(key for key in current if previous.get(key) == current[key]))
        if first is None and matched:
            first, confirmed, sustained = r - 1, r, matched
        rounds.append(
            RoundDistance(
                round_number=r,
                distance=squared.sqrt(),
                noise_radius=radius.sqrt(),
                excess_distance=excess.sqrt(),
                breaches=tuple(breaches),
            )
        )
        previous = current
    return Detection(
        first_round=first,
        confirmed_round=confirmed,
        sustained_metrics=sustained,
        rounds=tuple(rounds),
    )
