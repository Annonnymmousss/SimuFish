"""Round-boundary stopping policy and exportable partial execution reports."""

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.domain.broadcast import BroadcastReceipt, RoundSnapshot, TokenUsage, Value
from app.domain.referee import RefereeConfig, RefereeState
from app.domain.scheduling import SchedulerConfig

StopReason = Literal[
    "max_rounds",
    "convergence",
    "budget_exhausted",
    "error_budget",
    "delivery_error",
    "user_pause",
    # The process stopped; the run paused at a checkpoint and resumes on boot.
    "shutdown",
    "cancelled",
    "execution_error",
]


class HaltingConfig(Value):
    max_rounds: int = Field(default=15, ge=1, le=10000, strict=True)
    convergence: bool = True
    tolerance: Decimal = Field(default=Decimal(0), ge=0, allow_inf_nan=False)


class ExecutionRecord(Value):
    run_id: UUID
    halting: HaltingConfig
    scheduler: SchedulerConfig
    status: Literal["running", "finalizing", "completed", "stopped", "paused", "cancelled"] = (
        "running"
    )
    carry_memory: bool = False
    reason: StopReason | None = None
    error_code: str | None = Field(default=None, max_length=100)


class ExecutionReport(Value):
    execution: ExecutionRecord
    run: RefereeConfig
    initial_state: RefereeState
    trace: tuple[BroadcastReceipt, ...]
    usage: TokenUsage

    @property
    def final_state(self) -> RefereeState:
        return self.trace[-1].snapshot.result.state if self.trace else self.initial_state


def error_budget_exceeded(failed: int, selected: int) -> bool:
    if not 0 <= failed <= selected:
        raise ValueError("failed turns must be within the selected turn count")
    # Strictly greater than 20%, with no floating-point boundary ambiguity.
    return failed * 5 > selected


def metric_vector(snapshot: RoundSnapshot) -> dict[str, Decimal]:
    """Economic state and current-round activity, excluding growing lifetime counters.

    Per-agent balances matter: conserved totals alone hide trades. Social activity
    counts are proxies, not a claim of semantic equilibrium.
    """
    state = snapshot.result.state
    vector = {
        f"balance:{actor}:{resource}": value
        for actor, balances in state.balances.items()
        for resource, value in balances.items()
    }
    vector.update({f"price:{item}": price for item, price in state.prices.items()})
    vector.update(
        {
            f"holding:{actor}:{item}": Decimal(n)
            for actor, h in state.holdings.items()
            for item, n in h.items()
        }
    )
    for name, groups in (("feature", state.features), ("trial", state.trials)):
        for item, values in groups.items():
            for value in values:
                vector[f"{name}:{item}:{value}"] = Decimal(1)
    vector.update({f"launch:{item}": Decimal(1) for item in state.launched})
    for resolution in snapshot.result.resolutions:
        key = f"action:{resolution.action.action}:{resolution.accepted}"
        vector[key] = vector.get(key, Decimal(0)) + 1
    vector["failed"] = Decimal(snapshot.metrics.round_failed_turns)
    vector["external_exposures"] = Decimal(sum(a.external_reach for a in snapshot.audiences))
    return vector


def converged(
    snapshots: tuple[RoundSnapshot, ...], *, roster: tuple[str, ...], tolerance: Decimal
) -> bool:
    """Three consecutive observations, bounded total range, and whole-roster coverage."""
    if len(snapshots) < 3:
        return False
    window = snapshots[-3:]
    if [s.result.round_number for s in window] != list(
        range(window[0].result.round_number, window[0].result.round_number + 3)
    ):
        raise ValueError("convergence needs consecutive rounds")
    if set(roster) - {s.agent_id for r in window for s in r.schedule.selections}:
        return False
    if any(s.metrics.round_failed_turns for s in window):
        return False
    vectors = [metric_vector(s) for s in window]
    keys = set().union(*vectors)
    return all(
        max(v.get(k, Decimal(0)) for v in vectors) - min(v.get(k, Decimal(0)) for v in vectors)
        <= tolerance
        for k in keys
    )


def stop_reason(
    snapshots: tuple[RoundSnapshot, ...],
    *,
    config: HaltingConfig,
    roster: tuple[str, ...],
    budget_exhausted: bool = False,
) -> StopReason | None:
    if budget_exhausted:
        return "budget_exhausted"
    if not snapshots:
        return None
    latest = snapshots[-1]
    if error_budget_exceeded(latest.metrics.round_failed_turns, latest.metrics.round_actions):
        return "error_budget"
    if latest.result.round_number >= config.max_rounds:
        return "max_rounds"
    if config.convergence and converged(snapshots, roster=roster, tolerance=config.tolerance):
        return "convergence"
    return None
