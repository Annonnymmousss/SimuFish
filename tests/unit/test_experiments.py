"""Paired seeds, explicit sample counts and descriptive finite-sample bands."""

from decimal import Decimal

import pytest
from app.domain.experiments import (
    aggregate,
    noise_bands,
    paired_observations,
    persona_seed,
    repeat_seeds,
    summarize,
)


def test_repeat_seeds_are_stable_unique_and_share_prefixes():
    assert repeat_seeds(7, 3) == repeat_seeds(7, 10)[:3]
    assert repeat_seeds(7, 3)[0] == 7
    assert len(set(repeat_seeds(7, 10))) == 10
    assert repeat_seeds(7, 3) != repeat_seeds(8, 3)


@pytest.mark.parametrize("seed,repeats", [(-1, 3), (1, 0), (1, 11)])
def test_repeat_plan_refuses_unbounded_work(seed, repeats):
    with pytest.raises(ValueError):
        repeat_seeds(seed, repeats)


def test_persona_pairing_controls_seed_actor_and_round_without_storage_identity():
    assert persona_seed(7, "alice", 1) == persona_seed(7, "alice", 1)
    assert (
        len(
            {
                persona_seed(s, actor, r)
                for s, actor, r in [
                    (7, "alice", 1),
                    (8, "alice", 1),
                    (7, "bob", 1),
                    (7, "alice", 2),
                ]
            }
        )
        == 4
    )


def test_summary_is_mean_and_sample_stddev_not_sem_or_population_variance():
    value = summarize([Decimal(1), Decimal(3), Decimal(5)], 3)
    assert (value.mean, value.sample_stddev, value.minimum, value.maximum) == (3, 2, 1, 5)
    assert summarize([Decimal(4)], 3).sample_stddev is None
    with pytest.raises(ValueError):
        summarize([], 3)


def test_partial_rounds_are_not_imputed_but_missing_coordinates_are_zero():
    series = aggregate(
        [
            {1: {"buy": Decimal(2)}, 2: {"buy": Decimal(8)}},
            {1: {"wait": Decimal(4)}},
        ]
    )
    assert series[0].metrics["buy"].mean == 1
    assert series[0].metrics["buy"].samples == 2
    assert series[1].metrics["buy"].mean == 8
    assert series[1].metrics["buy"].samples == 1
    assert series[1].metrics["buy"].expected == 2
    assert series[1].metrics["buy"].sample_stddev is None


def test_paired_delta_uses_matched_indices_not_all_cross_products():
    left = [{1: {"x": Decimal(10)}}, {1: {"x": Decimal(100)}}]
    right = [{1: {"x": Decimal(12)}}, {1: {"x": Decimal(97)}}]
    deltas = aggregate(paired_observations(left, right))
    assert deltas[0].metrics["x"].mean == Decimal("-0.5")
    band = noise_bands(deltas)[0]
    assert (band.lower, band.upper, band.samples) == (-3, 3, 2)
    assert not noise_bands(aggregate([{1: {"x": Decimal(7)}}]))
    with pytest.raises(ValueError):
        paired_observations(left, right[:1])


def test_aa_replay_publishes_zero_observed_band_without_inventing_epsilon():
    identical = [{1: {"x": Decimal(4)}}] * 3
    band = noise_bands(aggregate(paired_observations(identical, identical)))[0]
    assert band.lower == band.upper == 0
    assert band.samples == 3
