"""Frozen nuisance controls and a one-factor robustness matrix."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.domain.broadcast import Value
from app.domain.world import ActionName

WeightName = Literal["relevance", "recency", "importance", "social", "redundancy"]
Factor = Annotated[float, Field(ge=0.8, le=1.2, allow_inf_nan=False)]


class PersonaControls(Value):
    prompt_variant: Literal["original", "p1", "p2", "p3"] = "original"
    retrieval_factors: dict[WeightName, Factor] = Field(default_factory=dict)
    output_tokens_cap: int = Field(default=2048, ge=1024, le=2048, strict=True)
    content_chars_cap: int = Field(default=480, ge=80, le=480, strict=True)

    def prompt_name(self, name: str) -> str:
        return name if self.prompt_variant == "original" else f"{name}.{self.prompt_variant}"


class AuditVariant(Value):
    name: str
    axis: Literal["baseline", "scheduler", "prompt", "retrieval", "verbosity"]
    scheduler: Literal["round_robin", "salience", "random"] = "round_robin"
    controls: PersonaControls = Field(default_factory=PersonaControls)


def audit_matrix() -> tuple[AuditVariant, ...]:
    return (
        AuditVariant(name="baseline", axis="baseline"),
        *(
            AuditVariant(name=f"scheduler-{policy}", axis="scheduler", scheduler=policy)
            for policy in ("salience", "random")
        ),
        *(
            AuditVariant(
                name=f"prompt-{variant}",
                axis="prompt",
                controls=PersonaControls(prompt_variant=variant),
            )
            for variant in ("p1", "p2", "p3")
        ),
        *(
            AuditVariant(
                name=f"retrieval-{weight}-{factor}",
                axis="retrieval",
                controls=PersonaControls(retrieval_factors={weight: factor}),
            )
            for weight in ("relevance", "recency", "importance", "social", "redundancy")
            for factor in (0.8, 1.2)
        ),
        AuditVariant(
            name="verbosity-tokens",
            axis="verbosity",
            controls=PersonaControls(output_tokens_cap=1024),
        ),
        AuditVariant(
            name="verbosity-content",
            axis="verbosity",
            controls=PersonaControls(content_chars_cap=160),
        ),
    )


class AuditClaim(Value):
    name: str = Field(min_length=1, max_length=300)
    kind: Literal["terminal_delta_positive", "first_action_round"]
    metric: str = ""
    action: ActionName = "wait"
    expected_round: int = Field(default=2, ge=1)

    @model_validator(mode="after")
    def _metric_required(self) -> AuditClaim:
        if self.kind == "terminal_delta_positive" and not self.metric.strip():
            raise ValueError("terminal price/metric claims require a named metric")
        return self
