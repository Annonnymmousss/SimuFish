"""Explicit executable bindings for reviewed world rules; no prose interpretation."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.domain.actions import Balance, Payload
from app.domain.world import ActionName, WorldRule

NonnegativeCount = Annotated[int, Field(strict=True, ge=0, le=1000000)]


def rule_key(rule: WorldRule) -> str:
    body = json.dumps(rule.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


class Selection(Payload):
    # Empty selections apply to everyone/every action. IDs are canonical.
    actors: tuple[str, ...] = ()
    actions: tuple[ActionName, ...] = ()


class BudgetRule(Selection):
    kind: Literal["budget"] = "budget"
    per_action: Balance | None = None
    per_round: Balance | None = None

    @model_validator(mode="after")
    def _bound(self) -> BudgetRule:
        if self.per_action is None and self.per_round is None:
            raise ValueError("budget rule needs a per-action or per-round cash outflow bound")
        return self


class CapacityRule(Selection):
    kind: Literal["capacity"] = "capacity"
    per_target_per_round: NonnegativeCount | None = None
    max_headcount: NonnegativeCount | None = None

    @model_validator(mode="after")
    def _bound(self) -> CapacityRule:
        if self.per_target_per_round is None and self.max_headcount is None:
            raise ValueError("capacity rule needs a shared-unit or workforce bound")
        return self


class LegalRule(Selection):
    kind: Literal["legal"] = "legal"
    allow: bool = Field(strict=True)
    max_amount: Balance | None = None
    min_credibility: Annotated[Balance, Field(le=1)] | None = None
    allowed_targets: tuple[str, ...] | None = None


class DiffusionRule(Selection):
    kind: Literal["diffusion"] = "diffusion"
    max_public_events_per_round: NonnegativeCount | None = None
    max_audience: NonnegativeCount | None = None

    @model_validator(mode="after")
    def _bound(self) -> DiffusionRule:
        if self.max_public_events_per_round is None and self.max_audience is None:
            raise ValueError("diffusion rule needs an event-rate or audience bound")
        return self


class PricingRule(Selection):
    kind: Literal["pricing"] = "pricing"
    minimum: Balance
    maximum: Balance

    @model_validator(mode="after")
    def _ordered(self) -> PricingRule:
        if self.minimum > self.maximum:
            raise ValueError("minimum price exceeds maximum price")
        return self


type Rule = Annotated[
    BudgetRule | CapacityRule | LegalRule | DiffusionRule | PricingRule,
    Field(discriminator="kind"),
]


class RuleBinding(Payload):
    rule_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    constraint: Rule
