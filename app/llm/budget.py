"""Per-run token budgets and the call context they are attributed to.

A run must never spend an unbounded number of tokens: on free tiers that means
burning the day's quota on one scenario. The guard refuses the call *before* it
reaches a provider and raises `BudgetExhaustedError`, which the Phase 10 run
executor handles by stopping the run gracefully with a partial-but-valid trace —
never by crashing mid-round.

Attribution uses a context variable so the simulation loop can set "this is run R,
agent A" once per turn instead of threading identifiers through every call site.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID

from app.core.logging import get_logger
from app.llm.errors import BudgetExhaustedError
from app.llm.ledger import LedgerSink

_log = get_logger("app.llm.budget")


@dataclass(frozen=True, slots=True)
class CallContext:
    """Who a model call belongs to. Empty outside a run (e.g. world building)."""

    run_id: UUID | None = None
    agent_id: str | None = None
    #: Simulation round, set by the Phase 10 loop. Part of a tool call's identity,
    #: so a replayed round cannot repeat a write.
    round: int | None = None
    #: Which attempt of a structured call this is (1-based). Set by the
    #: structured-output runner; this is what makes first-pass rate computable.
    structured_attempt: int | None = None


_CONTEXT: ContextVar[CallContext | None] = ContextVar("llm_call_context", default=None)


def current_context() -> CallContext:
    """The ambient context, or an empty one outside any run."""
    return _CONTEXT.get() or CallContext()


@contextmanager
def call_context(
    run_id: UUID | None = None,
    agent_id: str | None = None,
    round: int | None = None,
    structured_attempt: int | None = None,
) -> Iterator[CallContext]:
    """Attribute every model call made inside this block to a run and agent."""
    parent = current_context()
    # Nesting inherits: an agent block inside a run block keeps the run id.
    context = CallContext(
        run_id=run_id if run_id is not None else parent.run_id,
        agent_id=agent_id if agent_id is not None else parent.agent_id,
        round=round if round is not None else parent.round,
        structured_attempt=(
            structured_attempt if structured_attempt is not None else parent.structured_attempt
        ),
    )
    token = _CONTEXT.set(context)
    try:
        yield context
    finally:
        _CONTEXT.reset(token)


class BudgetGuard:
    """Enforces a per-run token ceiling, seeded from the ledger.

    Spend is counted in *billable* tokens: a cache replay costs the provider
    nothing, so it neither consumes budget nor is blocked by one.
    """

    def __init__(self, ledger: LedgerSink, *, ceiling: int, warn_fraction: float = 0.8) -> None:
        self._ledger = ledger
        self._ceiling = ceiling
        self._warn_at = int(ceiling * warn_fraction)
        self._spent: dict[UUID, int] = {}
        self._warned: set[UUID] = set()

    @property
    def ceiling(self) -> int:
        return self._ceiling

    async def spent(self, run_id: UUID) -> int:
        """Billable tokens so far, loaded from the ledger on first use per process."""
        if run_id not in self._spent:
            self._spent[run_id] = await self._ledger.billable_tokens_for_run(run_id)
        return self._spent[run_id]

    async def remaining(self, run_id: UUID) -> int:
        return max(0, self._ceiling - await self.spent(run_id))

    async def check(self, run_id: UUID | None) -> None:
        """Raise before a provider is reached if this run is out of budget."""
        if run_id is None:
            return
        spent = await self.spent(run_id)
        if spent >= self._ceiling:
            raise BudgetExhaustedError(
                f"Run {run_id} has spent {spent:,} of its {self._ceiling:,} token budget.",
                run_id=run_id,
                spent=spent,
                ceiling=self._ceiling,
            )
        if spent >= self._warn_at and run_id not in self._warned:
            self._warned.add(run_id)
            _log.warning(
                "llm.budget_warning",
                run_id=str(run_id),
                spent=spent,
                ceiling=self._ceiling,
                remaining=self._ceiling - spent,
            )

    async def record(self, run_id: UUID | None, billable_tokens: int) -> None:
        if run_id is None or billable_tokens <= 0:
            return
        self._spent[run_id] = await self.spent(run_id) + billable_tokens
