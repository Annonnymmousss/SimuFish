"""Immutable run options and cooperative control intent."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.domain.actions import ActionTerms, Money
from app.domain.audit import PersonaControls
from app.domain.broadcast import Value
from app.domain.events import Event
from app.domain.halting import ExecutionReport
from app.domain.referee import Units
from app.domain.rules import RuleBinding
from app.domain.semantic import SemanticBatch
from app.domain.world import ActionName

ControlIntent = Literal["running", "paused", "cancelled"]
Risk = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class RunOptions(Value):
    persona_controls: PersonaControls = Field(default_factory=PersonaControls)
    paired_randomness: bool = False
    carry_memory: bool = False
    semantic_seed: tuple[SemanticBatch, ...] | None = None
    action_risks: dict[str, dict[ActionName, Risk]] = Field(default_factory=dict)
    questions: dict[str, str] = Field(default_factory=dict)


class ManagedRunReport(ExecutionReport):
    run_id: UUID
    requested_action: ControlIntent
    config_hash: str | None = None


class RunSetup(Value):
    ownership: dict[str, str] = Field(default_factory=dict)
    terms: dict[str, dict[ActionName, ActionTerms]] = Field(default_factory=dict)
    rules: tuple[RuleBinding, ...] = ()
    holdings: dict[str, dict[str, Units]] = Field(default_factory=dict)
    prices: dict[str, Money] = Field(default_factory=dict)
    launched: tuple[str, ...] = ()
    initial_events: tuple[Event, ...] = ()


class RunLaunch(ManagedRunReport):
    repeat_group_id: UUID
    run_ids: tuple[UUID, ...]
