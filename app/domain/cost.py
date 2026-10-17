"""Cost accounting value objects.

These live in the domain because both the LLM layer (which creates them) and the
infrastructure layer (which stores them) need the same shape. Pure data and
arithmetic — no provider types, no I/O.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from uuid import UUID


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """One model call: what it produced, what it cost, and who it belongs to."""

    task: str
    model: str
    provider: str
    #: "ok", "cache_hit", or the error code the caller saw.
    outcome: str
    input_tokens: int
    output_tokens: int
    latency_ms: float
    cache_hit: bool
    attempts: int
    failed_over: bool
    #: What the call would have cost on a paid tier; we run on free tiers.
    cost_usd: float
    estimated_usage: bool
    #: Content hash of the prompt template that produced this call.
    #: Deliberately has no default: template-less calls are legitimate (an agent
    #: may build messages from a schema), but every construction site must say so
    #: explicitly rather than silently losing the attribution.
    prompt_version: str | None
    run_id: UUID | None = None
    agent_id: str | None = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def billable_tokens(self) -> int:
        """Tokens that actually reached a provider — what a budget is spent on."""
        return 0 if self.cache_hit else self.total_tokens


@dataclass(frozen=True, slots=True)
class CostRollup:
    """Aggregated spend for one run."""

    calls: int = 0
    cache_hits: int = 0
    failures: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    billable_tokens: int = 0
    #: Tokens from calls with no prompt template behind them. Reported separately
    #: so `by_prompt_version` plus this always accounts for every token: a
    #: breakdown whose parts do not sum to the total cannot be trusted.
    unattributed_tokens: int = 0
    cost_usd: float = 0.0
    by_model: dict[str, int] = field(default_factory=dict)
    by_task: dict[str, int] = field(default_factory=dict)
    by_prompt_version: dict[str, int] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def cache_hit_rate(self) -> float:
        return 0.0 if not self.calls else round(self.cache_hits / self.calls, 4)

    @classmethod
    def of(cls, entries: Iterable[LedgerEntry]) -> CostRollup:
        items = list(entries)
        by_model: Counter[str] = Counter()
        by_task: Counter[str] = Counter()
        by_prompt: Counter[str] = Counter()
        unattributed = 0
        for entry in items:
            by_model[entry.model] += entry.total_tokens
            by_task[entry.task] += entry.total_tokens
            if entry.prompt_version:
                by_prompt[entry.prompt_version] += entry.total_tokens
            else:
                unattributed += entry.total_tokens
        return cls(
            calls=len(items),
            cache_hits=sum(1 for e in items if e.cache_hit),
            failures=sum(1 for e in items if e.outcome not in ("ok", "cache_hit")),
            input_tokens=sum(e.input_tokens for e in items),
            output_tokens=sum(e.output_tokens for e in items),
            billable_tokens=sum(e.billable_tokens for e in items),
            unattributed_tokens=unattributed,
            cost_usd=round(sum(e.cost_usd for e in items), 6),
            by_model=dict(by_model),
            by_task=dict(by_task),
            by_prompt_version=dict(by_prompt),
        )
