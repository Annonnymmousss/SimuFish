"""Closed action payloads and read-only admission checks, before referee execution.

Costs and current balances come from trusted caller state. The model supplies
intent and quantities, never its own prices, permissions or resource balances.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, RootModel

from app.domain.events import Event, audience_for
from app.domain.memory import MemoryScope
from app.domain.world import (
    ARCHETYPE_ACTIONS,
    ActionName,
    AgentProfile,
    Archetype,
    Resource,
    World,
    WorldRule,
)

Money = Annotated[
    Decimal,
    Field(gt=0, le=Decimal("1000000000000"), max_digits=15, decimal_places=2, allow_inf_nan=False),
]
Balance = Annotated[
    Decimal,
    Field(
        ge=0, le=Decimal("1000000000000000"), max_digits=18, decimal_places=2, allow_inf_nan=False
    ),
]
Count = Annotated[int, Field(strict=True, ge=1, le=1000000)]


class Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class AgentTarget(Payload):
    kind: Literal["agent"] = "agent"
    id: str = Field(min_length=1, max_length=64)


class EntityTarget(Payload):
    kind: Literal["entity"] = "entity"
    id: str = Field(min_length=1, max_length=120)


class EventTarget(Payload):
    kind: Literal["event"] = "event"
    id: str = Field(min_length=1, max_length=64)


type Target = Annotated[AgentTarget | EntityTarget | EventTarget, Field(discriminator="kind")]


class ActionBase(Payload):
    reason: str = Field(min_length=1, max_length=400)
    content: str = Field(default="", max_length=1000)
    citations: tuple[Annotated[str, Field(min_length=1, max_length=32)], ...] = Field(
        default=(), max_length=8
    )


class WrittenAction(ActionBase):
    content: str = Field(min_length=1, max_length=1000)


class Wait(ActionBase):
    action: Literal["wait"] = "wait"
    content: Literal[""] = ""
    citations: tuple[()] = ()


class Trial(ActionBase):
    action: Literal["trial"] = "trial"
    target: EntityTarget


class Buy(ActionBase):
    action: Literal["buy"] = "buy"
    target: EntityTarget
    quantity: Count


class Churn(ActionBase):
    action: Literal["churn"] = "churn"
    target: EntityTarget


class Post(WrittenAction):
    action: Literal["post"] = "post"
    channel: Literal["public_feed"] = "public_feed"


class Reply(WrittenAction):
    action: Literal["reply"] = "reply"
    target: EventTarget


class DM(WrittenAction):
    action: Literal["dm"] = "dm"
    target: AgentTarget


class RequestRFP(WrittenAction):
    action: Literal["request_rfp"] = "request_rfp"
    target: EntityTarget


class EscalateToLegal(WrittenAction):
    action: Literal["escalate_to_legal"] = "escalate_to_legal"
    target: EntityTarget


class PriceChange(ActionBase):
    action: Literal["price_change"] = "price_change"
    target: EntityTarget
    new_price: Money


class LaunchFeature(WrittenAction):
    action: Literal["launch_feature"] = "launch_feature"
    target: EntityTarget


class FudPost(WrittenAction):
    action: Literal["fud_post"] = "fud_post"
    target: EntityTarget


class Poach(ActionBase):
    action: Literal["poach"] = "poach"
    target: EntityTarget
    count: Count


class Invest(ActionBase):
    action: Literal["invest"] = "invest"
    target: EntityTarget
    amount: Money


class Pass(ActionBase):
    action: Literal["pass"] = "pass"
    target: EntityTarget


class PublishMemo(WrittenAction):
    action: Literal["publish_memo"] = "publish_memo"
    channel: Literal["public_feed", "private"] = "public_feed"


class PressureFounder(WrittenAction):
    action: Literal["pressure_founder"] = "pressure_founder"
    target: AgentTarget


class Review(WrittenAction):
    action: Literal["review"] = "review"
    target: EntityTarget
    rating: Annotated[int, Field(strict=True, ge=1, le=5)]


class Amplify(WrittenAction):
    action: Literal["amplify"] = "amplify"
    target: EventTarget


class Criticise(WrittenAction):
    action: Literal["criticise"] = "criticise"
    target: EntityTarget


class Inquiry(WrittenAction):
    action: Literal["inquiry"] = "inquiry"
    target: EntityTarget


class Warning(WrittenAction):
    action: Literal["warning"] = "warning"
    target: EntityTarget


class Fine(ActionBase):
    action: Literal["fine"] = "fine"
    target: EntityTarget
    amount: Money


class NoAction(ActionBase):
    action: Literal["no_action"] = "no_action"
    target: EntityTarget


class Interview(WrittenAction):
    action: Literal["interview"] = "interview"
    target: AgentTarget


class PublishStory(WrittenAction):
    action: Literal["publish_story"] = "publish_story"
    target: EntityTarget


class Launch(WrittenAction):
    action: Literal["launch"] = "launch"
    target: EntityTarget


class Campaign(WrittenAction):
    action: Literal["campaign"] = "campaign"
    target: EntityTarget
    spend: Money


class Hire(ActionBase):
    action: Literal["hire"] = "hire"
    count: Count


class Respond(WrittenAction):
    action: Literal["respond"] = "respond"
    target: EventTarget


type Action = Annotated[
    Wait
    | Trial
    | Buy
    | Churn
    | Post
    | Reply
    | DM
    | RequestRFP
    | EscalateToLegal
    | PriceChange
    | LaunchFeature
    | FudPost
    | Poach
    | Invest
    | Pass
    | PublishMemo
    | PressureFounder
    | Review
    | Amplify
    | Criticise
    | Inquiry
    | Warning
    | Fine
    | NoAction
    | Interview
    | PublishStory
    | Launch
    | Campaign
    | Hire
    | Respond,
    Field(discriminator="action"),
]
type SMBAction = Annotated[
    Wait | Trial | Buy | Churn | Post | Reply | DM, Field(discriminator="action")
]
type EnterpriseAction = Annotated[
    Wait | Trial | Buy | Churn | Post | Reply | DM | RequestRFP | EscalateToLegal,
    Field(discriminator="action"),
]
type IncumbentAction = Annotated[
    Wait | PriceChange | LaunchFeature | FudPost | Poach, Field(discriminator="action")
]
type InvestorAction = Annotated[
    Wait | Invest | Pass | PublishMemo | PressureFounder, Field(discriminator="action")
]
type InfluencerAction = Annotated[
    Wait | Post | Review | Amplify | Criticise, Field(discriminator="action")
]
type RegulatorAction = Annotated[
    Wait | Inquiry | Warning | Fine | NoAction, Field(discriminator="action")
]
type JournalistAction = Annotated[Wait | Interview | PublishStory, Field(discriminator="action")]
type StartupAction = Annotated[
    Wait | PriceChange | Launch | Campaign | Hire | Respond, Field(discriminator="action")
]


class ActionDecision(RootModel[Action]):
    model_config = ConfigDict(frozen=True)


class SMBDecision(ActionDecision):
    root: SMBAction


class EnterpriseDecision(ActionDecision):
    root: EnterpriseAction


class IncumbentDecision(ActionDecision):
    root: IncumbentAction


class InvestorDecision(ActionDecision):
    root: InvestorAction


class InfluencerDecision(ActionDecision):
    root: InfluencerAction


class RegulatorDecision(ActionDecision):
    root: RegulatorAction


class JournalistDecision(ActionDecision):
    root: JournalistAction


class StartupDecision(ActionDecision):
    root: StartupAction


DECISIONS: Mapping[Archetype, type[ActionDecision]] = {
    "customer_smb": SMBDecision,
    "customer_enterprise": EnterpriseDecision,
    "incumbent": IncumbentDecision,
    "investor": InvestorDecision,
    "influencer": InfluencerDecision,
    "regulator": RegulatorDecision,
    "journalist": JournalistDecision,
    "startup": StartupDecision,
}
ACTION_MODELS: tuple[type[ActionBase], ...] = (
    Wait,
    Trial,
    Buy,
    Churn,
    Post,
    Reply,
    DM,
    RequestRFP,
    EscalateToLegal,
    PriceChange,
    LaunchFeature,
    FudPost,
    Poach,
    Invest,
    Pass,
    PublishMemo,
    PressureFounder,
    Review,
    Amplify,
    Criticise,
    Inquiry,
    Warning,
    Fine,
    NoAction,
    Interview,
    PublishStory,
    Launch,
    Campaign,
    Hire,
    Respond,
)


class ActionTerms(Payload):
    """Code-assessed overhead, plus per-unit costs for buy/hire/poach counts.

    Explicit investment/campaign cash is added in code, so a zero quote cannot
    make it free. A fine is a liability for its target, not a regulator expense.
    Terms are required even when they explicitly declare an action free.
    """

    fixed: Mapping[Resource, Balance] = Field(default_factory=dict)
    per_unit: Mapping[Resource, Balance] = Field(default_factory=dict)


class ActionContext(Payload):
    scope: MemoryScope
    round_number: int = Field(ge=0)
    world: World
    resources: Mapping[Resource, Balance]
    terms: Mapping[ActionName, ActionTerms] = Field(default_factory=dict)
    # A run-scoped feed supplied by the caller; visibility/time are checked below.
    events: tuple[Event, ...] = ()
    prices: Mapping[str, Money] = Field(default_factory=dict)


@dataclass(frozen=True)
class LegalVerdict:
    allowed: bool
    reason: str


class LegalChecker(Protocol):
    """Trusted code interprets a rule. None means unsupported, never permission."""

    def check(self, rule: WorldRule, action: Action) -> LegalVerdict | None: ...


Stage = Literal["schema", "action_set", "affordable", "legal", "target", "persona", "resolution"]


@dataclass(frozen=True)
class ActionIssue:
    stage: Stage
    code: str
    reason: str


@dataclass(frozen=True)
class ActionValidation:
    costs: Mapping[Resource, Decimal]
    issue: ActionIssue | None = None

    @property
    def accepted(self) -> bool:
        return self.issue is None


def action_costs(action: Action, terms: ActionTerms) -> dict[Resource, Decimal]:
    units = (
        action.quantity
        if isinstance(action, Buy)
        else (action.count if isinstance(action, Hire | Poach) else 1)
    )
    costs: dict[Resource, Decimal] = {
        resource: terms.fixed.get(resource, Decimal(0))
        + units * terms.per_unit.get(resource, Decimal(0))
        for resource in ("budget", "headcount", "attention")
    }
    for resource in ("inventory", "credibility"):
        if resource in terms.fixed or resource in terms.per_unit:
            costs[resource] = terms.fixed.get(resource, Decimal(0)) + units * terms.per_unit.get(
                resource, Decimal(0)
            )
    if isinstance(action, Invest):
        costs["budget"] += action.amount
    elif isinstance(action, Campaign):
        costs["budget"] += action.spend
    return costs


def visible_events(context: ActionContext) -> tuple[Event, ...]:
    return tuple(
        event
        for event in context.events
        if event.round <= context.round_number
        and context.scope.agent_id in audience_for(event, context.world.agent_ids)
    )


def validate_action(
    action: Action,
    profile: AgentProfile,
    context: ActionContext,
    *,
    legal_checker: LegalChecker | None = None,
) -> ActionValidation:
    """Ordered admission only: never debit resources or apply world effects."""
    if (
        context.scope.agent_id != profile.agent_id
        or profile.agent_id not in context.world.agent_ids
    ):
        raise ValueError("validation context must include the acting profile in its scoped roster")
    roster_profile = next(
        item for item in context.world.agent_profiles if item.agent_id == profile.agent_id
    )
    if roster_profile.archetype != profile.archetype:
        raise ValueError("validation roster and persona archetypes differ")
    if not context.world.approved_by_human:
        raise ValueError("action validation requires an approved world")
    if (
        action.action not in profile.action_set
        or action.action not in ARCHETYPE_ACTIONS[profile.archetype]
    ):
        return ActionValidation(
            {},
            ActionIssue(
                "action_set", "not_in_action_set", "Action is outside this persona's action set."
            ),
        )
    # A wait is an internal no-op, not something prose rules can make unsafe.
    if isinstance(action, Wait):
        return ActionValidation({})
    terms = context.terms.get(action.action)
    if terms is None:
        return ActionValidation(
            {},
            ActionIssue(
                "affordable",
                "cost_unavailable",
                "No trusted cost terms are available for this action.",
            ),
        )
    costs = action_costs(action, terms)
    if isinstance(action, Buy) and action.target.id in context.prices:
        costs["budget"] += context.prices[action.target.id] * action.quantity
    for resource, cost in costs.items():
        if cost > context.resources.get(resource, Decimal(0)):
            return ActionValidation(
                costs,
                ActionIssue(
                    "affordable",
                    "unaffordable",
                    f"Insufficient {resource}: requires {cost}, "
                    f"available {context.resources.get(resource, Decimal(0))}.",
                ),
            )
    for rule in context.world.rules:
        if rule.kind != "legal":
            continue
        verdict = legal_checker.check(rule, action) if legal_checker is not None else None
        if verdict is None:
            return ActionValidation(
                costs,
                ActionIssue(
                    "legal",
                    "legal_unresolved",
                    f"Legal rule has no code assessment: {rule.statement}",
                ),
            )
        if verdict.allowed is not True:
            return ActionValidation(
                costs,
                ActionIssue(
                    "legal",
                    "illegal",
                    verdict.reason[:400] or "The world rule prohibits this action.",
                ),
            )
    target = getattr(action, "target", None)
    if isinstance(target, AgentTarget):
        if target.id not in context.world.agent_ids:
            return ActionValidation(
                costs,
                ActionIssue(
                    "target", "target_not_found", "Target agent is not in this run's world."
                ),
            )
        if target.id == profile.agent_id:
            return ActionValidation(
                costs, ActionIssue("target", "self_target", "This action requires another agent.")
            )
        if (
            isinstance(action, PressureFounder)
            and next(
                item.archetype
                for item in context.world.agent_profiles
                if item.agent_id == target.id
            )
            != "startup"
        ):
            return ActionValidation(
                costs,
                ActionIssue("target", "target_type", "Founder pressure requires a startup agent."),
            )
    elif isinstance(target, EntityTarget):
        # Canonical IDs only: aliases are display/search input, not new targets.
        entity = next((item for item in context.world.entities if item.name == target.id), None)
        if entity is None:
            return ActionValidation(
                costs,
                ActionIssue("target", "target_not_found", "Target entity is not in this world."),
            )
        commerce = isinstance(
            action, Trial | Buy | Churn | RequestRFP | PriceChange | Review | Criticise
        )
        company = isinstance(action, Invest | Pass | Poach | FudPost)
        product = isinstance(action, Launch | LaunchFeature)
        if (
            (commerce and entity.type not in {"company", "product"})
            or (company and entity.type != "company")
            or (product and entity.type != "product")
        ):
            return ActionValidation(
                costs,
                ActionIssue(
                    "target", "target_type", "Target entity has the wrong type for this action."
                ),
            )
    elif isinstance(target, EventTarget):
        visible = {item.id: item for item in visible_events(context)}
        if target.id not in visible:
            return ActionValidation(
                costs,
                ActionIssue(
                    "target",
                    "target_not_found",
                    "Target event is absent from this agent's visible feed at this round.",
                ),
            )
        if isinstance(action, Amplify) and visible[target.id].visibility != "public":
            return ActionValidation(
                costs,
                ActionIssue(
                    "target",
                    "target_visibility",
                    "Only public events may be amplified.",
                ),
            )
    return ActionValidation(costs)


def rejected_action(
    context: ActionContext,
    issue: ActionIssue,
    *,
    attempt: int,
    action: Action | None = None,
    fingerprint: str = "",
) -> Event:
    """Replay-stable, private audit record for every failed proposal attempt."""
    body = action.model_dump(mode="json") if action is not None else None
    identity = json.dumps(
        [str(context.scope), context.round_number, attempt, body, issue.code, fingerprint],
        sort_keys=True,
        separators=(",", ":"),
    )
    name = action.action if action is not None else "proposal"
    return Event(
        id=hashlib.sha256(identity.encode()).hexdigest(),
        round=context.round_number,
        actor_id=context.scope.agent_id,
        type="system",
        visibility="private",
        summary=f"{context.scope.agent_id}'s {name} rejected: {issue.reason}"[:400],
        payload={
            "event_type": "rejected_action",
            "run_id": str(context.scope.run_id),
            "attempt": attempt,
            "stage": issue.stage,
            "code": issue.code,
            "reason": issue.reason[:400],
            "action": body,
        },
    )
