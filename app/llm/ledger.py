"""Writing ledger entries for model calls.

The entry and rollup shapes live in `app.domain.cost` so that infrastructure can
store them without importing this layer. Here we only build entries from provider
types and define where they go.

Every `ModelRouter.complete` writes exactly one row — including failures and cache
hits — so "where did the tokens go?" is answerable from data rather than logs. A
cache hit records the tokens it would have cost but is marked non-billable, which
keeps the hit rate and the real spend separable.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from app.core.logging import get_logger
from app.domain.broadcast import TokenUsage
from app.domain.cost import CostRollup, LedgerEntry
from app.llm.base import ChatResponse
from app.llm.registry import ModelSpec, Task

__all__ = [
    "CostRollup",
    "InMemoryLedger",
    "LedgerEntry",
    "LedgerSink",
    "entry_for_response",
    "failure_entry",
]

_log = get_logger("app.llm.ledger")


def entry_for_response(
    *,
    task: Task,
    spec: ModelSpec,
    response: ChatResponse,
    attempts: int,
    failed_over: bool,
    run_id: UUID | None,
    agent_id: str | None,
    prompt_version: str | None,
    structured_attempt: int | None = None,
) -> LedgerEntry:
    cache_hit = bool(response.metadata.get("cache_hit", False))
    usage = response.usage
    return LedgerEntry(
        task=task,
        model=response.model,
        provider=response.provider,
        outcome="cache_hit" if cache_hit else "ok",
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        latency_ms=response.latency_ms,
        cache_hit=cache_hit,
        attempts=attempts,
        failed_over=failed_over,
        # A replay is free; the notional figure is what the call would have cost.
        cost_usd=0.0
        if cache_hit
        else spec.notional_cost_usd(usage.input_tokens, usage.output_tokens),
        estimated_usage=usage.estimated,
        prompt_version=prompt_version,
        run_id=run_id,
        agent_id=agent_id,
        structured_attempt=structured_attempt,
    )


def failure_entry(
    *,
    task: Task,
    spec: ModelSpec,
    outcome: str,
    attempts: int,
    run_id: UUID | None,
    agent_id: str | None,
    prompt_version: str | None,
    structured_attempt: int | None = None,
) -> LedgerEntry:
    """A terminal failure. Usage is unknown, so it is recorded as zero, not guessed."""
    return LedgerEntry(
        task=task,
        model=spec.name,
        provider=spec.provider,
        outcome=outcome,
        input_tokens=0,
        output_tokens=0,
        latency_ms=0.0,
        cache_hit=False,
        attempts=attempts,
        failed_over=False,
        cost_usd=0.0,
        estimated_usage=False,
        prompt_version=prompt_version,
        run_id=run_id,
        agent_id=agent_id,
        structured_attempt=structured_attempt,
    )


class LedgerSink(Protocol):
    """Persistence for ledger entries."""

    async def record(self, entry: LedgerEntry) -> None: ...

    async def entries_for_run(self, run_id: UUID) -> Sequence[LedgerEntry]: ...

    async def billable_tokens_for_run(self, run_id: UUID) -> int: ...

    async def usage_for_run(self, run_id: UUID) -> TokenUsage:
        """The run's usage totals, without loading every entry (called every round)."""
        ...


class InMemoryLedger:
    """Default sink: used by tests, and by any call made outside a run."""

    def __init__(self) -> None:
        self.entries: list[LedgerEntry] = []

    async def record(self, entry: LedgerEntry) -> None:
        self.entries.append(entry)
        _log.debug(
            "llm.ledger",
            task=entry.task,
            model=entry.model,
            outcome=entry.outcome,
            tokens=entry.total_tokens,
            cost_usd=entry.cost_usd,
        )

    async def entries_for_run(self, run_id: UUID) -> Sequence[LedgerEntry]:
        return [entry for entry in self.entries if entry.run_id == run_id]

    async def billable_tokens_for_run(self, run_id: UUID) -> int:
        return sum(e.billable_tokens for e in self.entries if e.run_id == run_id)

    async def usage_for_run(self, run_id: UUID) -> TokenUsage:
        return TokenUsage.of(await self.entries_for_run(run_id))
