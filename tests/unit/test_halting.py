"""Boundary policy checks: failure thresholds, convergence and inspectable traces."""

from decimal import Decimal

import pytest
from app.domain.actions import Wait
from app.domain.broadcast import RoundSnapshot
from app.domain.halting import (
    HaltingConfig,
    converged,
    error_budget_exceeded,
    metric_vector,
    stop_reason,
)
from pydantic import ValidationError

from tests.unit.test_broadcast import batch_for, snapshot_for


def history():
    snapshots: list[RoundSnapshot] = []
    for n in range(1, 4):
        batch, schedule = batch_for(("buyer_a", Wait(reason="Observe")), round_number=n)
        previous = snapshots[-1] if snapshots else None
        snapshots.append(
            snapshot_for(
                batch,
                schedule,
                previous=previous,
                before=previous.result.state if previous else None,
            )
        )
    return tuple(snapshots)


@pytest.mark.parametrize(
    ("failed", "total", "paused"),
    [(0, 0, False), (0, 4, False), (1, 5, False), (1, 4, True), (2, 6, True), (4, 4, True)],
)
def test_error_threshold_is_strict(failed, total, paused):
    assert error_budget_exceeded(failed, total) is paused


@pytest.mark.parametrize(("failed", "total"), [(-1, 4), (5, 4), (0, -1)])
def test_invalid_failure_counts(failed, total):
    with pytest.raises(ValueError):
        error_budget_exceeded(failed, total)


def test_three_round_window_and_roster_coverage():
    snapshots = history()
    assert metric_vector(snapshots[0]) == metric_vector(snapshots[2])
    assert converged(snapshots, roster=("buyer_a",), tolerance=Decimal(0))
    assert not converged(snapshots[:2], roster=("buyer_a",), tolerance=Decimal(0))
    assert not converged(snapshots, roster=("buyer_a", "buyer_b"), tolerance=Decimal(0))
    assert stop_reason(snapshots, config=HaltingConfig(), roster=("buyer_a",)) == "convergence"


def test_convergence_compares_total_range_not_only_neighbor_deltas():
    snapshots = history()
    adjusted = []
    for i, snapshot in enumerate(snapshots):
        prices = {**snapshot.result.state.prices, "Product": Decimal(10) + Decimal(i) / 10}
        state = snapshot.result.state.model_copy(update={"prices": prices})
        adjusted.append(
            snapshot.model_copy(
                update={"result": snapshot.result.model_copy(update={"state": state})}
            )
        )
    assert not converged(tuple(adjusted), roster=("buyer_a",), tolerance=Decimal("0.15"))
    assert converged(tuple(adjusted), roster=("buyer_a",), tolerance=Decimal("0.2"))


def test_agent_balances_detect_conserved_resource_transfer():
    snapshot = history()[0]
    balances = {actor: dict(values) for actor, values in snapshot.result.state.balances.items()}
    balances["buyer_a"]["budget"] -= 10
    balances["seller"]["budget"] += 10
    state = snapshot.result.state.model_copy(update={"balances": balances})
    changed = snapshot.model_copy(
        update={"result": snapshot.result.model_copy(update={"state": state})}
    )
    assert snapshot.metrics.resource_totals == changed.metrics.resource_totals
    assert metric_vector(snapshot) != metric_vector(changed)


def test_failures_cannot_look_like_convergence():
    snapshots = history()
    bad = snapshots[-1].model_copy(
        update={"metrics": snapshots[-1].metrics.model_copy(update={"round_failed_turns": 1})}
    )
    assert not converged((*snapshots[:-1], bad), roster=("buyer_a",), tolerance=Decimal(0))
    assert (
        stop_reason((*snapshots[:-1], bad), config=HaltingConfig(max_rounds=3), roster=("buyer_a",))
        == "error_budget"
    )
    assert (
        stop_reason(
            (bad,), config=HaltingConfig(max_rounds=3), roster=("buyer_a",), budget_exhausted=True
        )
        == "budget_exhausted"
    )


def test_max_rounds_disable_convergence_and_empty_history():
    snapshots = history()
    assert (
        stop_reason(snapshots, config=HaltingConfig(max_rounds=3), roster=("buyer_a",))
        == "max_rounds"
    )
    assert (
        stop_reason(snapshots, config=HaltingConfig(convergence=False), roster=("buyer_a",)) is None
    )
    assert stop_reason((), config=HaltingConfig(), roster=()) is None
    assert (
        stop_reason((), config=HaltingConfig(), roster=(), budget_exhausted=True)
        == "budget_exhausted"
    )


def test_invalid_window_and_config():
    snapshots = history()
    with pytest.raises(ValueError):
        converged(
            (snapshots[0], snapshots[0], snapshots[2]), roster=("buyer_a",), tolerance=Decimal(0)
        )
    for kwargs in (
        {"max_rounds": 0},
        {"max_rounds": True},
        {"tolerance": "NaN"},
        {"tolerance": -1},
    ):
        with pytest.raises(ValidationError):
            HaltingConfig(**kwargs)
