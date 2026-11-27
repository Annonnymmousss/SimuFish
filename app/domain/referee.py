"""Pure deterministic resolution. Persistence serializes rounds around this engine."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import Field, ValidationError, model_validator

from app.domain.actions import (
    DM,
    Action,
    ActionContext,
    ActionIssue,
    ActionTerms,
    Balance,
    Buy,
    Churn,
    EventTarget,
    Fine,
    Hire,
    Invest,
    Launch,
    LaunchFeature,
    LegalVerdict,
    Money,
    Payload,
    Poach,
    PriceChange,
    PublishMemo,
    Wait,
    rejected_action,
    validate_action,
)
from app.domain.events import Event, Visibility, audience_for
from app.domain.memory import MemoryScope
from app.domain.rules import (
    BudgetRule,
    CapacityRule,
    DiffusionRule,
    LegalRule,
    PricingRule,
    RuleBinding,
    Selection,
    rule_key,
)
from app.domain.world import ActionName, Resource, World, WorldRule

RESOURCES: tuple[Resource, ...] = ("budget", "headcount", "attention", "inventory", "credibility")
RECORDED_ACTIONS: frozenset[ActionName] = frozenset(
    {
        "wait",
        "post",
        "reply",
        "dm",
        "request_rfp",
        "escalate_to_legal",
        "fud_post",
        "pass",
        "publish_memo",
        "pressure_founder",
        "review",
        "amplify",
        "criticise",
        "inquiry",
        "warning",
        "no_action",
        "interview",
        "publish_story",
        "campaign",
        "respond",
    }
)
ZERO = Decimal(0)
Units = Annotated[int, Field(strict=True, ge=0, le=1000000)]


def canonical(value: Payload) -> str:
    return json.dumps(value.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


class RefereeConfig(Payload):
    run_id: UUID
    seed: int = Field(ge=0)
    world: World
    ownership: Mapping[str, str] = Field(default_factory=dict)
    terms: Mapping[str, Mapping[ActionName, ActionTerms]] = Field(default_factory=dict)
    rules: tuple[RuleBinding, ...] = ()
    holdings: Mapping[str, Mapping[str, Units]] = Field(default_factory=dict)
    prices: Mapping[str, Money] = Field(default_factory=dict)
    launched: tuple[str, ...] = ()
    initial_events: tuple[Event, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> RefereeConfig:
        if not self.world.approved_by_human or not self.world.agent_profiles:
            raise ValueError("referee needs an approved world with an agent roster")
        roster = set(self.world.agent_ids)
        entities = self.world.entity_names
        if (set(self.terms) | set(self.holdings) | set(self.ownership.values())) - roster:
            raise ValueError("referee configuration names unknown agents")
        if (set(self.ownership) | set(self.prices) | set(self.launched)) - entities:
            raise ValueError("referee configuration names unknown entities")
        if any(set(items) - entities for items in self.holdings.values()):
            raise ValueError("holdings name unknown entities")
        if any(
            not any(
                entity.name == name and entity.type == "product" for entity in self.world.entities
            )
            for name in self.launched
        ):
            raise ValueError("only products have launch state")
        bindings = {item.rule_key: item.constraint for item in self.rules}
        if len(bindings) != len(self.rules):
            raise ValueError("duplicate executable rule binding")
        known = {rule_key(rule): rule for rule in self.world.rules}
        if set(bindings) - set(known):
            raise ValueError("rule binding does not match this world's exact reviewed rule")
        for key, rule in known.items():
            if rule.enforced_by == "code" and key not in bindings:
                raise ValueError(f"code rule needs an executable binding: {key}")
            if key in bindings and bindings[key].kind != rule.kind:
                raise ValueError("executable binding has the wrong rule kind")
        for binding in bindings.values():
            if set(binding.actors) - roster:
                raise ValueError("rule selection names unknown actors")
            if (
                isinstance(binding, LegalRule)
                and binding.allowed_targets is not None
                and set(binding.allowed_targets) - (entities | roster)
            ):
                raise ValueError("legal allowlist names unknown targets")
        if len({event.id for event in self.initial_events}) != len(self.initial_events):
            raise ValueError("duplicate initial event IDs")
        if any(event.round != 0 for event in self.initial_events):
            raise ValueError("initial events must belong to round zero")
        return self


class RefereeState(Payload):
    run_id: UUID
    round_number: int = Field(ge=0)
    balances: Mapping[str, Mapping[Resource, Balance]]
    holdings: Mapping[str, Mapping[str, Units]]
    prices: Mapping[str, Money]
    launched: tuple[str, ...] = ()
    features: Mapping[str, tuple[str, ...]] = Field(default_factory=dict)
    trials: Mapping[str, tuple[str, ...]] = Field(default_factory=dict)
    events: tuple[Event, ...] = ()

    @model_validator(mode="after")
    def _accounting(self) -> RefereeState:
        for actor, balances in self.balances.items():
            if set(balances) != set(RESOURCES):
                raise ValueError("every agent needs every resource balance")
            if balances["credibility"] > 1:
                raise ValueError("credibility must stay between zero and one")
            if balances["headcount"] != balances["headcount"].to_integral_value():
                raise ValueError("headcount must be integral")
            if balances["inventory"] != sum(self.holdings.get(actor, {}).values()):
                raise ValueError("inventory balance must equal the agent's holdings")
        if set(self.holdings) - set(self.balances):
            raise ValueError("holdings belong to an unknown agent")
        return self


class Submission(Payload):
    agent_id: str = Field(min_length=1, max_length=64)
    action: Action


class RoundRequest(Payload):
    run_id: UUID
    round_number: int = Field(ge=1)
    actions: tuple[Submission, ...]

    @model_validator(mode="after")
    def _once(self) -> RoundRequest:
        if len({item.agent_id for item in self.actions}) != len(self.actions):
            raise ValueError("an agent may submit only one action per round")
        return self

    @property
    def fingerprint(self) -> str:
        body = self.model_copy(
            update={"actions": tuple(sorted(self.actions, key=lambda x: x.agent_id))}
        )
        return hashlib.sha256(canonical(body).encode()).hexdigest()


class LedgerEntry(Payload):
    agent_id: str
    resource: Resource
    before: Balance
    after: Balance
    delta: Decimal
    event_id: str


class Transfer(Payload):
    sender: str
    recipient: str
    resource: Resource
    amount: Balance


class Resolution(Payload):
    agent_id: str
    action: Action
    accepted: bool
    event: Event
    costs: Mapping[Resource, Balance] = Field(default_factory=dict)
    transfers: tuple[Transfer, ...] = ()
    entries: tuple[LedgerEntry, ...] = ()
    priority: int
    tie_break: str


class RoundResult(Payload):
    run_id: UUID
    round_number: int
    fingerprint: str
    resolutions: tuple[Resolution, ...]
    state: RefereeState

    @property
    def events(self) -> tuple[Event, ...]:
        return tuple(item.event for item in self.resolutions)


def initial_state(config: RefereeConfig) -> RefereeState:
    balances: dict[str, dict[Resource, Decimal]] = {}
    for profile in config.world.agent_profiles:
        inventory = sum(config.holdings.get(profile.agent_id, {}).values())
        values = {
            resource: Decimal(str(profile.resources.get(resource, 0))) for resource in RESOURCES
        }
        if "inventory" not in profile.resources:
            values["inventory"] = Decimal(inventory)
        if "credibility" not in profile.resources:
            values["credibility"] = Decimal("0.50")
        balances[profile.agent_id] = values
    return RefereeState(
        run_id=config.run_id,
        round_number=0,
        balances=balances,
        holdings=config.holdings,
        prices=config.prices,
        launched=config.launched,
        events=config.initial_events,
    )


def _target(action: Action) -> str:
    target = getattr(action, "target", None)
    return str(target.id) if target is not None else ""


def _units(action: Action) -> int:
    return (
        action.quantity
        if isinstance(action, Buy)
        else (action.count if isinstance(action, Hire | Poach) else 1)
    )


def _selected(rule: Selection, actor: str, action: Action) -> bool:
    return (not rule.actors or actor in rule.actors) and (
        not rule.actions or action.action in rule.actions
    )


class RuleEngine:
    """A legal-checker view for admission; resolution also checks post-state limits."""

    def __init__(self, config: RefereeConfig, state: RefereeState, actor: str) -> None:
        self.config, self.state, self.actor = config, state, actor
        self.bindings = {item.rule_key: item.constraint for item in config.rules}

    def check(self, rule: WorldRule, action: Action) -> LegalVerdict | None:
        constraint = self.bindings.get(rule_key(rule))
        if not isinstance(constraint, LegalRule):
            return None
        if not _selected(constraint, self.actor, action):
            return LegalVerdict(True, "Rule does not apply to this actor/action.")
        amount = getattr(action, "amount", getattr(action, "spend", ZERO))
        allowed = constraint.allow
        if constraint.max_amount is not None and amount > constraint.max_amount:
            allowed = False
        if constraint.min_credibility is not None and (
            self.state.balances[self.actor]["credibility"] < constraint.min_credibility
        ):
            allowed = False
        if (
            constraint.allowed_targets is not None
            and _target(action) not in constraint.allowed_targets
        ):
            allowed = False
        return LegalVerdict(
            allowed,
            "Executable legal rule permits the action."
            if allowed
            else f"Legal threshold/permission failed: {rule.statement}",
        )


def action_context(
    config: RefereeConfig, state: RefereeState, actor: str, round_number: int
) -> ActionContext:
    if state.run_id != config.run_id or actor not in state.balances:
        raise ValueError("referee context has the wrong run or actor")
    terms = dict(config.terms.get(actor, {}))
    # Admission and resolution both add the authoritative target price in code.
    return ActionContext(
        scope=MemoryScope(run_id=config.run_id, agent_id=actor),
        round_number=round_number,
        world=config.world,
        resources=state.balances[actor],
        terms=terms,
        events=state.events,
        prices=state.prices,
    )


def _priority(action: Action) -> int:
    if isinstance(action, Fine):
        return 0
    if isinstance(action, PriceChange):
        return 1
    if isinstance(action, Wait):
        return 9
    return 2


def _tie(config: RefereeConfig, request: RoundRequest, item: Submission) -> str:
    identity = f"referee:{config.seed}:{request.round_number}:{item.agent_id}"
    return hashlib.sha256(identity.encode()).hexdigest()


def _visibility(
    action: Action, actor: str, state: RefereeState, config: RefereeConfig
) -> tuple[Visibility, tuple[str, ...]]:
    if isinstance(action, Wait | Buy | Invest | Churn | Poach | Hire) or action.action in {
        "trial",
        "pass",
        "no_action",
        "escalate_to_legal",
        "request_rfp",
    }:
        recipient = config.ownership.get(_target(action))
        return (
            ("dm", (recipient,))
            if recipient is not None and recipient != actor
            else ("private", ())
        )
    if isinstance(action, DM) or action.action in {"pressure_founder", "interview"}:
        return "dm", (_target(action),)
    if isinstance(action, PublishMemo) and action.channel == "private":
        return "private", ()
    if isinstance(getattr(action, "target", None), EventTarget) and action.action in {
        "reply",
        "respond",
    }:
        thread = next(item for item in state.events if item.id == _target(action))
        if thread.visibility == "private":
            return "private", ()
        if thread.visibility == "dm":
            recipients = tuple(sorted(audience_for(thread, config.world.agent_ids) - {actor}))
            return ("dm", recipients) if recipients else ("private", ())
    return "public", ()


def _event(
    config: RefereeConfig, state: RefereeState, request: RoundRequest, item: Submission
) -> Event:
    action = item.action
    identity = f"resolved:{config.run_id}:{request.round_number}:{canonical(item)}"
    visibility, recipients = _visibility(action, item.agent_id, state, config)
    details = action.model_dump(mode="json", exclude={"reason", "citations"})
    summary = f"{item.agent_id} resolved {action.action}"
    if _target(action):
        summary += f" for {_target(action)}"
    if isinstance(action, Invest | Fine):
        summary += f" for {action.amount:.2f} cash units"
    elif isinstance(action, PriceChange):
        summary += f" at price {action.new_price:.2f}"
    elif isinstance(action, Buy):
        summary += f": {action.quantity} units"
    elif isinstance(action, Hire | Poach):
        summary += f": {action.count} staff"
    elif action.content:
        summary += f": {action.content}"
    return Event(
        id=hashlib.sha256(identity.encode()).hexdigest(),
        round=request.round_number,
        actor_id=item.agent_id,
        type="action",
        visibility=visibility,
        recipients=recipients,
        summary=summary[:400],
        payload={"event_type": "resolved_action", **details},
    )


class ResolutionRejected(Exception):
    def __init__(self, code: str, reason: str) -> None:
        self.issue = ActionIssue("resolution", code, reason)


def _effects(
    config: RefereeConfig, state: RefereeState, item: Submission, costs: Mapping[Resource, Decimal]
) -> tuple[RefereeState, tuple[Transfer, ...], dict[str, Decimal]]:
    actor, action = item.agent_id, item.action
    balances = {key: dict(value) for key, value in state.balances.items()}
    holdings = {key: dict(value) for key, value in state.holdings.items()}
    prices, trials, features = dict(state.prices), dict(state.trials), dict(state.features)
    launched = set(state.launched)
    transfers: list[Transfer] = []
    spent = {actor: costs.get("budget", ZERO)}
    target = _target(action)
    inventory_cost = costs.get("inventory", ZERO)
    if inventory_cost:
        if (
            not target
            or inventory_cost != inventory_cost.to_integral_value()
            or holdings.get(actor, {}).get(target, 0) < inventory_cost
        ):
            raise ResolutionRejected(
                "inventory_cost", "Inventory costs need whole units of the targeted holding."
            )
        holdings[actor][target] -= int(inventory_cost)
    for resource, cost in costs.items():
        balances[actor][resource] -= cost

    def owner() -> str:
        recipient = config.ownership.get(target)
        if recipient is None:
            raise ResolutionRejected("unowned_target", "Target needs an explicit resource owner.")
        if recipient == actor:
            raise ResolutionRejected("self_transaction", "This transaction needs another agent.")
        return recipient

    def transfer(
        sender: str, recipient: str, resource: Resource, amount: Decimal, *, prepaid: bool = False
    ) -> None:
        if not prepaid:
            balances[sender][resource] -= amount
        balances[recipient][resource] += amount
        transfers.append(
            Transfer(sender=sender, recipient=recipient, resource=resource, amount=amount)
        )

    if isinstance(action, Buy):
        seller = owner()
        if target not in prices:
            raise ResolutionRejected("price_unavailable", "Target has no authoritative price.")
        entity = config.world.entity(target)
        if entity is not None and entity.type == "product" and target not in launched:
            raise ResolutionRejected("not_launched", "Product is not launched.")
        if holdings.get(seller, {}).get(target, 0) < action.quantity:
            raise ResolutionRejected("stock_exhausted", "Seller has insufficient stock.")
        transfer(actor, seller, "budget", prices[target] * action.quantity, prepaid=True)
        transfer(seller, actor, "inventory", Decimal(action.quantity))
        holdings.setdefault(seller, {})[target] -= action.quantity
        holdings.setdefault(actor, {})[target] = (
            holdings.get(actor, {}).get(target, 0) + action.quantity
        )
        trials[actor] = tuple(name for name in trials.get(actor, ()) if name != target)
    elif isinstance(action, Invest):
        transfer(actor, owner(), "budget", action.amount, prepaid=True)
    elif isinstance(action, Fine):
        payer = owner()
        transfer(payer, actor, "budget", action.amount)
        spent[payer] = spent.get(payer, ZERO) + action.amount
    elif isinstance(action, Poach):
        transfer(owner(), actor, "headcount", Decimal(action.count))
    elif isinstance(action, Hire):
        balances[actor]["headcount"] += action.count
    elif isinstance(action, Churn):
        seller = owner()
        quantity = holdings.get(actor, {}).get(target, 0)
        if quantity == 0 and target not in trials.get(actor, ()):
            raise ResolutionRejected("not_a_customer", "No holding or trial can be churned.")
        if quantity:
            transfer(actor, seller, "inventory", Decimal(quantity))
            holdings.setdefault(actor, {})[target] = 0
            holdings.setdefault(seller, {})[target] = (
                holdings.get(seller, {}).get(target, 0) + quantity
            )
        trials[actor] = tuple(name for name in trials.get(actor, ()) if name != target)
    elif isinstance(action, PriceChange | Launch | LaunchFeature):
        if config.ownership.get(target) != actor:
            raise ResolutionRejected("not_owner", "Only the declared owner can change this entity.")
        if isinstance(action, PriceChange):
            prices[target] = action.new_price
        elif isinstance(action, Launch):
            if target in launched:
                raise ResolutionRejected("already_launched", "Product is already launched.")
            launched.add(target)
        else:
            previous = features.get(target, ())
            if action.content in previous:
                raise ResolutionRejected("duplicate_feature", "Feature is already recorded.")
            features[target] = (*previous, action.content)
    elif action.action == "trial":
        if target in trials.get(actor, ()):
            raise ResolutionRejected("already_trialling", "Trial is already active.")
        trials[actor] = (*trials.get(actor, ()), target)
    elif action.action not in RECORDED_ACTIONS:
        raise ResolutionRejected("unsupported_action", "Action has no code resolver.")
    # Recorded communications/decisions already paid their code-quoted costs.
    try:
        updated = RefereeState(
            run_id=state.run_id,
            round_number=state.round_number,
            balances=balances,
            holdings=holdings,
            prices=prices,
            launched=tuple(sorted(launched)),
            trials=trials,
            features=features,
            events=state.events,
        )
    except ValidationError as error:
        raise ResolutionRejected(
            "resource_bounds", "Resolution would violate resource/stock bounds."
        ) from error
    return updated, tuple(transfers), spent


def resolve_round(config: RefereeConfig, state: RefereeState, request: RoundRequest) -> RoundResult:
    # Defensive snapshots: Pydantic frozen models still contain mutable mappings.
    config = RefereeConfig.model_validate_json(config.model_dump_json())
    state = RefereeState.model_validate_json(state.model_dump_json())
    request = RoundRequest.model_validate_json(request.model_dump_json())
    if request.run_id != config.run_id or state.run_id != config.run_id:
        raise ValueError("round belongs to another run")
    if request.round_number != state.round_number + 1:
        raise ValueError("rounds must be contiguous")
    if set(state.balances) != set(config.world.agent_ids):
        raise ValueError("resource roster differs from run configuration")
    if {item.agent_id for item in request.actions} - set(config.world.agent_ids):
        raise ValueError("submission names an unknown actor")
    ordered = sorted(
        request.actions,
        key=lambda item: (_priority(item.action), _tie(config, request, item), item.agent_id),
    )
    starting_feed = state.events
    usage: dict[tuple[str, str], Decimal] = {}
    resolutions: list[Resolution] = []
    for item in ordered:
        actor, action = item.agent_id, item.action
        context = action_context(config, state, actor, request.round_number).model_copy(
            update={"events": starting_feed}
        )
        validation = validate_action(
            action,
            next(p for p in config.world.agent_profiles if p.agent_id == actor),
            context,
            legal_checker=RuleEngine(config, state, actor),
        )
        issue = validation.issue
        if issue is None and not isinstance(action, Wait):
            bound = {binding.rule_key for binding in config.rules}
            if any(rule_key(rule) not in bound for rule in config.world.rules):
                issue = ActionIssue(
                    "legal", "rule_unresolved", "A world rule has no executable assessment."
                )
        costs = dict(validation.costs)
        candidate = state
        transfers: tuple[Transfer, ...] = ()
        outcome = None
        increments: dict[tuple[str, str], Decimal] = {}
        if issue is None:
            try:
                candidate, transfers, spent = _effects(config, state, item, costs)
                outcome = _event(config, state, request, item)
                if not isinstance(action, Wait):
                    for binding in config.rules:
                        rule = binding.constraint
                        key = binding.rule_key
                        if isinstance(rule, BudgetRule):
                            for payer, amount in spent.items():
                                if not _selected(rule, payer, action):
                                    continue
                                counter = (key, payer)
                                if (rule.per_action is not None and amount > rule.per_action) or (
                                    rule.per_round is not None
                                    and usage.get(counter, ZERO) + amount > rule.per_round
                                ):
                                    raise ResolutionRejected(
                                        "budget_limit", "Executable cash outflow limit exceeded."
                                    )
                                increments[counter] = amount
                        elif _selected(rule, actor, action):
                            counter = (key, _target(action) or actor)
                            if isinstance(rule, CapacityRule):
                                units = Decimal(_units(action))
                                if (
                                    rule.per_target_per_round is not None
                                    and usage.get(counter, ZERO) + units > rule.per_target_per_round
                                ):
                                    raise ResolutionRejected(
                                        "capacity_limit",
                                        "Shared target capacity for this round is exhausted.",
                                    )
                                if rule.max_headcount is not None and any(
                                    values["headcount"] > rule.max_headcount
                                    for name, values in candidate.balances.items()
                                    if not rule.actors or name in rule.actors
                                ):
                                    raise ResolutionRejected(
                                        "capacity_limit", "Workforce capacity exceeded."
                                    )
                                increments[counter] = units
                            elif isinstance(rule, DiffusionRule):
                                counter = (key, "public")
                                public = Decimal(outcome.visibility == "public")
                                if (
                                    rule.max_audience is not None
                                    and len(audience_for(outcome, config.world.agent_ids))
                                    > rule.max_audience
                                ):
                                    raise ResolutionRejected(
                                        "diffusion_limit",
                                        "Audience exceeds the configured diffusion cap.",
                                    )
                                if (
                                    rule.max_public_events_per_round is not None
                                    and usage.get(counter, ZERO) + public
                                    > rule.max_public_events_per_round
                                ):
                                    raise ResolutionRejected(
                                        "diffusion_limit", "Public-event rate cap exceeded."
                                    )
                                increments[counter] = public
                            elif isinstance(rule, PricingRule):
                                price = (
                                    action.new_price
                                    if isinstance(action, PriceChange)
                                    else (
                                        state.prices.get(_target(action))
                                        if isinstance(action, Buy)
                                        else None
                                    )
                                )
                                if price is not None and not rule.minimum <= price <= rule.maximum:
                                    raise ResolutionRejected(
                                        "pricing_limit",
                                        "Price is outside the executable pricing bounds.",
                                    )
            except ResolutionRejected as error:
                issue = error.issue
        if issue is not None:
            event = rejected_action(context, issue, attempt=1, action=action)
            resolutions.append(
                Resolution(
                    agent_id=actor,
                    action=action,
                    accepted=False,
                    event=event,
                    costs=costs,
                    priority=_priority(action),
                    tie_break=_tie(config, request, item),
                )
            )
            state = state.model_copy(update={"events": (*state.events, event)})
            continue
        assert outcome is not None
        entries = tuple(
            LedgerEntry(
                agent_id=name,
                resource=resource,
                before=values[resource],
                after=candidate.balances[name][resource],
                delta=candidate.balances[name][resource] - values[resource],
                event_id=outcome.id,
            )
            for name, values in sorted(state.balances.items())
            for resource in RESOURCES
            if values[resource] != candidate.balances[name][resource]
        )
        for counter, increment in increments.items():
            usage[counter] = usage.get(counter, ZERO) + increment
        state = candidate.model_copy(update={"events": (*candidate.events, outcome)})
        resolutions.append(
            Resolution(
                agent_id=actor,
                action=action,
                accepted=True,
                event=outcome,
                costs=costs,
                transfers=transfers,
                entries=entries,
                priority=_priority(action),
                tie_break=_tie(config, request, item),
            )
        )
    state = state.model_copy(update={"round_number": request.round_number})
    return RoundResult(
        run_id=config.run_id,
        round_number=request.round_number,
        fingerprint=request.fingerprint,
        resolutions=tuple(resolutions),
        state=state,
    )
