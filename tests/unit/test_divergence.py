"""Calibrated finite-sample detection without circular A-vs-A suppression."""

from decimal import Decimal

import pytest
from app.domain.divergence import detect_divergence
from app.domain.experiments import MetricRound, summarize


def series(rows):
    return tuple(
        MetricRound(
            round_number=r,
            metrics={key: summarize([Decimal(str(v))] * 3, 3) for key, v in values.items()},
        )
        for r, values in enumerate(rows, 1)
    )


def test_held_out_aa_within_inclusive_band_does_not_fire():
    result = detect_divergence(
        series([{"x": 100}] * 3), series([{"x": 1}, {"x": -1}, {"x": 0}]), series([{"x": 1}] * 3)
    )
    assert result.first_round is None and not result.sustained_metrics
    assert all(not point.breaches for point in result.rounds)


def test_onset_is_first_of_two_sustained_rounds_not_confirmation():
    result = detect_divergence(
        series([{"x": 100}] * 4),
        series([{"x": 0}, {"x": 2}, {"x": 3}, {"x": 4}]),
        series([{"x": 1}] * 4),
    )
    assert (result.first_round, result.confirmed_round) == (2, 3)
    assert result.sustained_metrics == ("x",)
    assert result.rounds[1].breaches[0].delta == 2


@pytest.mark.parametrize(
    "rows",
    [
        [{"x": 0}, {"x": 3}, {"x": 0}],
        [{"x": 3}, {"x": -3}, {"x": 3}],
        [{"x": 3, "y": 0}, {"x": 0, "y": 3}, {"x": 3, "y": 0}],
    ],
)
def test_spikes_direction_reversal_and_alternating_coordinates_do_not_confirm(rows):
    result = detect_divergence(
        series([{"x": 100, "y": 100}] * 3), series(rows), series([{"x": 1, "y": 1}] * 3)
    )
    assert result.first_round is None


def test_decrease_can_confirm_and_zero_noise_does_not_need_arbitrary_epsilon():
    result = detect_divergence(
        series([{"x": 10}] * 2), series([{"x": -1}] * 2), series([{"x": 0}] * 2)
    )
    assert result.first_round == 1
    assert result.rounds[0].breaches[0].direction == "decrease"
    assert result.rounds[0].noise_radius == 0


def test_new_sparse_coordinate_has_structural_zero_calibration():
    result = detect_divergence(
        series([{"wait": 4}] * 2), series([{"buy": 1}] * 2), series([{"wait": 0}] * 2)
    )
    assert result.sustained_metrics == ("buy",)
    assert result.rounds[0].breaches[0].upper == 0


def test_distance_scaling_and_box_boundary_are_explicit():
    result = detect_divergence(
        series([{"money": 100, "count": 4}] * 2),
        series([{"money": 10, "count": 1}] * 2),
        series([{"money": 5, "count": 1}] * 2),
    )
    point = result.rounds[0]
    assert point.distance == Decimal("0.0725").sqrt()
    assert point.noise_radius == Decimal("0.065").sqrt()
    assert point.excess_distance == Decimal("0.05")
    assert result.sustained_metrics == ("money",)


def test_missing_or_duplicate_rounds_and_mismatched_calibration_are_rejected():
    normal = series([{"x": 1}] * 3)
    for broken in [normal[:1] + normal[2:], (normal[0], normal[0]), normal[:2], ()]:
        with pytest.raises(ValueError):
            detect_divergence(normal, broken, normal)


def test_partial_or_nonfinite_summary_is_not_a_zero_noise_estimate():
    normal = series([{"x": 1}] * 2)
    for summary in [
        summarize([Decimal(1)], 3),
        normal[0].metrics["x"].model_copy(update={"mean": Decimal("Infinity")}),
    ]:
        bad = (MetricRound(round_number=1, metrics={"x": summary}), normal[1])
        with pytest.raises(ValueError):
            detect_divergence(normal, normal, bad)
