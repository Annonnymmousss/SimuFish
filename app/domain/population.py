"""Seeded synthetic populations; declared priors, never inferred facts about people."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from math import isfinite
from random import Random
from statistics import pvariance
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.world import (
    ARCHETYPE_ACTIONS,
    AgentProfile,
    Archetype,
    Entity,
    Relationship,
    Trait,
)


class PopulationError(ValueError):
    """The requested synthetic population cannot be constructed safely."""


LOW_PRICE = "Minimize market prices."
HIGH_PRICE = "Maximize market prices."
MEASURED_TRAITS: tuple[Trait, ...] = (
    "risk_tolerance",
    "skepticism",
    "herd_bias",
    "patience",
    "verbosity",
)


class Uniform(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    low: float = Field(ge=0, le=1)
    high: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def ordered(self) -> Uniform:
        if self.high < self.low:
            raise PopulationError("uniform bounds must be ordered")
        return self


class ArchetypeTemplate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    archetype: Archetype
    goals: tuple[str, ...]
    traits: Mapping[Trait, Uniform]


# Wide priors are intentional: archetype determines affordances, not a personality clone.
# Temperature remains within the router's 0.4 ceiling rather than creating false diversity.
TEMPLATES: tuple[ArchetypeTemplate, ...] = tuple(
    ArchetypeTemplate(
        archetype=role,
        goals=(
            (LOW_PRICE, goal)
            if role in {"customer_smb", "customer_enterprise"}
            else (HIGH_PRICE, goal)
            if role in {"startup", "incumbent"}
            else (goal,)
        ),
        traits={
            **{trait: Uniform(low=0.05, high=0.95) for trait in MEASURED_TRAITS},
            "price_sensitivity": Uniform(
                low=0.4 if role.startswith("customer") else 0.05, high=0.95
            ),
            "trend_following": Uniform(low=0.05, high=0.95),
            "temperature": Uniform(low=0.1, high=0.4),
        },
    )
    for role, goal in zip(
        get_args(Archetype),
        (
            "Choose affordable products with demonstrable value.",
            "Protect procurement reliability and compliance.",
            "Defend existing market share against new entrants.",
            "Invest in businesses with sustainable returns.",
            "Build an audience through useful product assessments.",
            "Protect consumers and enforce lawful conduct.",
            "Publish verifiable information in the public interest.",
            "Grow adoption while keeping the business solvent.",
        ),
        strict=True,
    )
)


class PopulationConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    count: int = Field(default=16, ge=8, le=64, strict=True)
    seed: int = Field(default=7, ge=0, strict=True)
    # Explicit identity mapping: an entity name must never be guessed from an archetype.
    bindings: dict[str, str] = Field(default_factory=dict)


class DiversityReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    variances: dict[Trait, float]
    conflicting_goals: bool
    problems: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not self.problems


def diversity(profiles: Sequence[AgentProfile]) -> DiversityReport:
    """Mechanical screening, not a claim about downstream action distributions.

    Conflict checks recognise the two explicitly declared price objectives only.
    Custom prose is preserved but cannot serve as evidence of goal opposition.
    """
    variances = {
        trait: pvariance([profile.traits.get(trait, 0.5) for profile in profiles])
        if profiles
        else 0.0
        for trait in MEASURED_TRAITS
    }
    low = {p.agent_id for p in profiles if LOW_PRICE in p.goals and HIGH_PRICE not in p.goals}
    high = {p.agent_id for p in profiles if HIGH_PRICE in p.goals and LOW_PRICE not in p.goals}
    conflict = any(a != b for a in low for b in high)
    problems: list[str] = []
    if len(profiles) < 8:
        problems.append("population needs at least eight personas")
    if len({p.agent_id for p in profiles}) != len(profiles):
        problems.append("persona ids must be unique")
    if sum(value >= 0.01 for value in variances.values()) < 4:
        problems.append("at least four mechanism traits need population variance >= 0.01")
    if not conflict:
        problems.append("retain opposing declared market-price goals on different personas")
    known = {p.agent_id for p in profiles}
    if any(set(p.trust) - known for p in profiles):
        problems.append("trust may only name roster members")
    if any(
        not p.resources
        or any(
            not isfinite(v) or not 0 <= v <= 1e15 or Decimal(str(v)) % Decimal("0.01") != 0
            for v in p.resources.values()
        )
        for p in profiles
    ):
        problems.append(
            "persona resources must be finite, bounded, nonempty, and use at most two decimals"
        )
    if any("wait" not in p.action_set for p in profiles):
        problems.append("every persona needs the safe wait action")
    if any(
        p.resources.get("credibility", 0.5) > 1
        or any(p.resources.get(key, 0) % 1 for key in ("headcount", "inventory"))
        for p in profiles
    ):
        problems.append("credibility must be <= 1 and headcount/inventory must be integral")
    return DiversityReport(
        variances=variances, conflicting_goals=conflict, problems=tuple(problems)
    )


def initialize_trust(
    profiles: Sequence[AgentProfile],
    entities: Sequence[Entity],
    relationships: Sequence[Relationship],
    bindings: Mapping[str, str],
) -> tuple[AgentProfile, ...]:
    """Directed follows strength overrides neutral 0.5; no reverse inference.

    Unbound personas remain neutral. Bindings explicitly connect world-graph
    entities to personas; being an investor does not establish who someone is.
    """
    known = {p.agent_id for p in profiles}
    names = {entity.name for entity in entities}
    if set(bindings) - known or set(bindings.values()) - names:
        raise PopulationError("persona bindings must name roster ids and canonical world entities")
    follows: dict[tuple[str, str], float] = {}
    for edge in relationships:
        if edge.type == "follows":
            key = (edge.source, edge.target)
            follows[key] = max(follows.get(key, 0.0), edge.strength)
    return tuple(
        profile.model_copy(
            update={
                "trust": {
                    other.agent_id: follows.get(
                        (bindings.get(profile.agent_id, ""), bindings.get(other.agent_id, "")), 0.5
                    )
                    for other in profiles
                    if other.agent_id != profile.agent_id
                }
            }
        )
        for profile in profiles
    )


class Population(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    profiles: tuple[AgentProfile, ...]
    report: DiversityReport
    attempts: int
    template_version: Literal["1"] = "1"


def generate_population(
    config: PopulationConfig,
    entities: Sequence[Entity] = (),
    relationships: Sequence[Relationship] = (),
    *,
    templates: Sequence[ArchetypeTemplate] = TEMPLATES,
    max_attempts: int = 5,
) -> Population:
    """Bounded resampling on an independent local RNG; no provider or global RNG."""
    if len(templates) != 8 or {t.archetype for t in templates} != set(get_args(Archetype)):
        raise PopulationError("templates must cover all eight archetypes exactly once")
    rng = Random(config.seed)
    for attempt in range(1, max_attempts + 1):
        profiles: list[AgentProfile] = []
        for index in range(config.count):
            template = templates[index % len(templates)]
            number = index // len(templates) + 1
            profiles.append(
                AgentProfile(
                    agent_id=f"{template.archetype}_{number}",
                    archetype=template.archetype,
                    name=f"{template.archetype.replace('_', ' ').title()} {number}",
                    goals=template.goals,
                    traits={
                        trait: rng.uniform(prior.low, prior.high)
                        for trait, prior in template.traits.items()
                    },
                    resources={
                        "budget": 1000,
                        "headcount": 1,
                        "attention": 20,
                        "inventory": 0,
                        "credibility": 0.5,
                    },
                    action_set=tuple(sorted(ARCHETYPE_ACTIONS[template.archetype])),
                )
            )
        trusted = initialize_trust(profiles, entities, relationships, config.bindings)
        report = diversity(trusted)
        if report.passed:
            return Population(profiles=trusted, report=report, attempts=attempt)
    raise PopulationError(f"population failed diversity after {max_attempts} attempts")
