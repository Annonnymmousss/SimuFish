"""Action payload contracts, ordered admission and private rejection audit events."""

from __future__ import annotations

from decimal import Decimal
from typing import get_args
from uuid import UUID

import pytest
from app.agents.action_contracts import action_contract, target_catalog
from app.agents.middleware import LLMPipeline
from app.agents.personas import AgentFactory
from app.domain.actions import (
    ACTION_MODELS,
    DECISIONS,
    DM,
    ActionContext,
    ActionDecision,
    ActionIssue,
    ActionTerms,
    ActionValidation,
    AgentTarget,
    Buy,
    Campaign,
    EntityTarget,
    EventTarget,
    Fine,
    Hire,
    Invest,
    LegalVerdict,
    PriceChange,
    Reply,
    Wait,
    action_costs,
    rejected_action,
    validate_action,
)
from app.domain.events import Event, audience_for
from app.domain.memory import MemoryScope
from app.domain.world import ARCHETYPE_ACTIONS, ActionName, AgentProfile, WorldRule
from app.llm.registry import TASK_MODELS
from hypothesis import given, settings
from hypothesis import strategies as st
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from tests.unit.test_llm_router import build_router
from tests.unit.test_personas import (
    INVEST,
    SCOPE,
    WAIT,
    MemoryHandle,
    action_context,
    context,
    profile,
)


def failure(result: ActionValidation) -> ActionIssue:
    assert result.issue is not None
    return result.issue


def investor(amount: str = "100.00", target: str = "Beta Payroll") -> Invest:
    return Invest(reason="Back the contract", amount=amount, target=EntityTarget(id=target))


def with_state(**updates) -> ActionContext:
    return ActionContext.model_validate(action_context().model_dump() | updates)


def test_models_cover_every_action_and_unions_match_each_archetype() -> None:
    assert {model.model_fields["action"].default for model in ACTION_MODELS} == set(
        get_args(ActionName)
    )
    assert len(ACTION_MODELS) == 30
    for archetype, decision in DECISIONS.items():
        schema = decision.model_json_schema()
        root = schema["$defs"][schema["$ref"].rsplit("/", 1)[-1]]
        assert set(root["discriminator"]["mapping"]) == ARCHETYPE_ACTIONS[archetype]
    with pytest.raises(ValidationError):
        DECISIONS["customer_smb"].model_validate(investor().model_dump())


@pytest.mark.parametrize("action", get_args(ActionName))
def test_each_action_round_trips_through_its_tagged_contract(action) -> None:
    model = next(model for model in ACTION_MODELS if model.model_fields["action"].default == action)
    payload: dict[str, object] = {"action": action, "reason": "A valid bounded proposal"}
    if model.model_fields["content"].is_required():
        payload["content"] = "An attributable statement."
    if target_field := model.model_fields.get("target"):
        kind = (
            "agent"
            if target_field.annotation is AgentTarget
            else "event"
            if target_field.annotation is EventTarget
            else "entity"
        )
        payload["target"] = {"kind": kind, "id": "some_target"}
    for field in ("quantity", "count", "rating"):
        if field in model.model_fields:
            payload[field] = 1
    for field in ("amount", "spend", "new_price"):
        if field in model.model_fields:
            payload[field] = "10.00"
    parsed = ActionDecision.model_validate(payload)
    assert parsed.root.action == action
    assert ActionDecision.model_validate_json(parsed.model_dump_json()) == parsed


@pytest.mark.parametrize("amount", ["-1", "0", "NaN", "Infinity", "100.001", "1e20", True])
def test_bad_money_is_never_a_valid_investment(amount) -> None:
    with pytest.raises(ValidationError):
        investor(amount=amount)


@pytest.mark.parametrize("quantity", [0, -1, True, 1.1, "2", 1000001])
def test_counts_are_positive_bounded_integers(quantity) -> None:
    with pytest.raises(ValidationError):
        Buy(reason="Buy seats", target=EntityTarget(id="Beta Payroll"), quantity=quantity)


@pytest.mark.parametrize(
    "changes",
    [
        {"amount": None},
        {"target": {"kind": "agent", "id": "seller_1"}},
        {"cash_balance": 99999},
        {"permitted": True},
        {"unit_price": 0},
    ],
)
def test_models_cannot_invent_costs_permissions_or_target_kinds(changes) -> None:
    with pytest.raises(ValidationError):
        ActionDecision.model_validate(investor().model_dump() | changes)


class LegalRuleChecker:
    def __init__(self, verdict: LegalVerdict | None) -> None:
        self.verdict = verdict
        self.calls = 0

    def check(self, rule, action):
        self.calls += 1
        return self.verdict


RULE = WorldRule(
    kind="legal",
    statement="Investments require regulatory clearance.",
    enforced_by="code",
    confidence=1,
    evidence="Regulatory clearance is required.",
)


def regulated_context(**updates) -> ActionContext:
    base = action_context()
    world = base.world.model_copy(update={"rules": (RULE,)})
    return ActionContext.model_validate(base.model_dump() | {"world": world} | updates)


def test_validator_order_action_set_then_affordable_then_legal_then_target() -> None:
    checker = LegalRuleChecker(LegalVerdict(False, "No regulatory clearance."))
    state = regulated_context(resources={"budget": "0"})
    restricted = profile().model_copy(update={"action_set": ("wait",)})
    result = validate_action(investor(target="missing"), restricted, state, legal_checker=checker)
    assert failure(result).stage == "action_set" and checker.calls == 0
    result = validate_action(investor(target="missing"), profile(), state, legal_checker=checker)
    assert failure(result).stage == "affordable" and checker.calls == 0
    state = regulated_context()
    result = validate_action(investor(target="missing"), profile(), state, legal_checker=checker)
    assert failure(result).stage == "legal" and checker.calls == 1
    checker.verdict = LegalVerdict(True, "Clearance verified by code.")
    result = validate_action(investor(target="missing"), profile(), state, legal_checker=checker)
    assert failure(result).stage == "target" and checker.calls == 2


def test_unresolved_legal_rules_fail_closed_and_wait_remains_safe() -> None:
    assert (
        failure(validate_action(investor(), profile(), regulated_context())).code
        == "legal_unresolved"
    )
    assert validate_action(Wait(reason="Observe"), profile(), regulated_context()).accepted
    checker = LegalRuleChecker(None)
    assert (
        failure(
            validate_action(investor(), profile(), regulated_context(), legal_checker=checker)
        ).code
        == "legal_unresolved"
    )


def test_costs_are_trusted_and_use_exact_decimal_arithmetic_without_debiting() -> None:
    action = Buy(reason="Purchase seats", target=EntityTarget(id="Beta Payroll"), quantity=3)
    terms = ActionTerms(fixed={"budget": "0.01"}, per_unit={"budget": "0.10", "attention": "0.25"})
    assert action_costs(action, terms) == {
        "budget": Decimal("0.31"),
        "headcount": 0,
        "attention": Decimal("0.75"),
    }
    state = with_state(resources={"budget": "100.00"}, terms={"invest": ActionTerms()})
    original = state.model_dump_json()
    assert validate_action(investor(), profile(), state).accepted
    assert state.model_dump_json() == original
    assert failure(validate_action(investor("100.01"), profile(), state)).code == "unaffordable"
    assert (
        failure(validate_action(investor(), profile(), with_state(terms={}))).code
        == "cost_unavailable"
    )


def test_explicit_spend_counts_but_regulators_do_not_pay_their_own_fines() -> None:
    terms = ActionTerms(fixed={"budget": "2"})
    assert action_costs(investor("10.00"), terms)["budget"] == 12
    campaign = Campaign(
        reason="Grow reach",
        content="Launch campaign",
        target=EntityTarget(id="Beta Payroll"),
        spend="20.00",
    )
    assert action_costs(campaign, terms)["budget"] == 22
    fine = Fine(reason="Violation", target=EntityTarget(id="Beta Payroll"), amount="500")
    assert action_costs(fine, terms)["budget"] == 2
    hire = Hire(reason="Increase capacity", count=2)
    assert (
        action_costs(hire, ActionTerms(per_unit={"headcount": "1", "budget": "100"}))["headcount"]
        == 2
    )
    price = PriceChange(reason="New quote", target=EntityTarget(id="Beta Payroll"), new_price="20")
    assert action_costs(price, ActionTerms())["budget"] == 0


@pytest.mark.parametrize(
    "resources", [{"budget": "Infinity"}, {"attention": "-1"}, {"headcount": "NaN"}]
)
def test_invalid_balances_cannot_pass_admission(resources) -> None:
    with pytest.raises(ValidationError):
        with_state(resources=resources)


def test_event_target_catalog_excludes_foreign_private_and_future_events() -> None:
    events = (
        Event(id="public", round=0, actor_id="seller_1", summary="Public announcement"),
        Event(id="private", round=0, actor_id="seller_1", visibility="private", summary="Private"),
        Event(id="future", round=1, actor_id="seller_1", summary="Future"),
        Event(
            id="dm",
            round=0,
            actor_id="seller_1",
            visibility="dm",
            recipients=(SCOPE.agent_id,),
            summary="For us",
        ),
    )
    base = AgentProfile(
        agent_id=SCOPE.agent_id,
        name="Buyer",
        archetype="customer_smb",
        goals=("Buy good software",),
        action_set=("wait", "reply", "dm"),
    )
    state = with_state(events=events, terms={"reply": ActionTerms(), "dm": ActionTerms()})
    state = with_state(
        events=events,
        terms=state.terms,
        world=state.world.model_copy(
            update={"agent_profiles": (base, state.world.agent_profiles[1])}
        ),
    )
    catalog = target_catalog(state)
    assert '"public"' in catalog and '"dm"' in catalog
    assert '"private"' not in catalog and '"future"' not in catalog
    for name in ("private", "future", "missing"):
        action = Reply(reason="Reply", content="Our response", target=EventTarget(id=name))
        assert failure(validate_action(action, base, state)).code == "target_not_found"
    assert validate_action(
        Reply(reason="Reply", content="Hello", target=EventTarget(id="dm")), base, state
    ).accepted
    assert (
        failure(
            validate_action(
                DM(reason="Discuss", content="Hello", target=AgentTarget(id=SCOPE.agent_id)),
                base,
                state,
            )
        ).code
        == "self_target"
    )


def test_target_entity_type_and_canonical_name_are_enforced() -> None:
    state = action_context()
    company = state.world.entities[0]
    world = state.world.model_copy(
        update={
            "entities": (company.model_copy(update={"type": "person", "aliases": ("Beta Alias",)}),)
        }
    )
    bad_type = with_state(world=world)
    assert failure(validate_action(investor(), profile(), bad_type)).code == "target_type"
    assert (
        failure(validate_action(investor(target="Beta Alias"), profile(), bad_type)).code
        == "target_not_found"
    )


def test_private_rejection_is_serializable_replay_stable_and_contains_reason() -> None:
    state = action_context()
    issue = ActionIssue("affordable", "unaffordable", "Not enough budget.")
    event = rejected_action(state, issue, attempt=1, action=investor())
    assert event == rejected_action(state, issue, attempt=1, action=investor())
    assert event.id != rejected_action(state, issue, attempt=2, action=investor()).id
    assert Event.model_validate_json(event.model_dump_json()) == event
    assert event.payload["event_type"] == "rejected_action"
    assert event.payload["reason"] in event.summary
    assert audience_for(event, state.world.agent_ids) == {SCOPE.agent_id}


async def test_repair_retains_rejection_events_and_typed_success() -> None:
    bad = AIMessage(content=str(INVEST.content).replace('"100.00"', '"1001.00"'))
    router, _ = build_router({TASK_MODELS["persona_turn"]: [bad, INVEST]}, llm_mode="live")
    agent = AgentFactory(LLMPipeline(router)).create(profile(), MemoryHandle())
    result = await agent.turn(context())
    assert result.source == "repair" and isinstance(result.proposal, Invest)
    assert len(result.rejections) == 1
    assert result.rejections[0].payload["stage"] == "affordable"
    assert result.rejections[0].payload["code"] == "unaffordable"
    assert result.rejections[0].visibility == "private"


async def test_every_schema_failure_is_recorded_before_safe_wait() -> None:
    router, _ = build_router(
        {TASK_MODELS["persona_turn"]: [AIMessage(content="not json")]}, llm_mode="live"
    )
    agent = AgentFactory(LLMPipeline(router)).create(profile(), MemoryHandle())
    result = await agent.turn(context())
    assert result.source == "fallback" and isinstance(result.proposal, Wait)
    assert [event.payload["attempt"] for event in result.rejections] == [1, 2, 3]
    assert all(
        event.payload["stage"] == "schema" and event.payload["action"] is None
        for event in result.rejections
    )
    assert len({event.id for event in result.rejections}) == 3


async def test_runtime_rejects_foreign_resource_snapshot_before_any_provider_call() -> None:
    router, models = build_router({}, llm_mode="live")
    agent = AgentFactory(LLMPipeline(router)).create(profile(), MemoryHandle())
    state = action_context().model_copy(
        update={"scope": MemoryScope(run_id=UUID(int=999), agent_id=SCOPE.agent_id)}
    )
    with pytest.raises(ValueError, match="scope or round"):
        await agent.turn(context().model_copy(update={"validation": state}))
    assert not models


async def test_legal_checker_runs_in_the_runtime_and_rejections_survive_repair() -> None:
    router, _ = build_router({TASK_MODELS["persona_turn"]: [INVEST, WAIT]}, llm_mode="live")
    checker = LegalRuleChecker(LegalVerdict(False, "Regulatory clearance is absent."))
    agent = AgentFactory(LLMPipeline(router), legal_checker=checker).create(
        profile(), MemoryHandle()
    )
    result = await agent.turn(context().model_copy(update={"validation": regulated_context()}))
    assert result.source == "repair" and isinstance(result.proposal, Wait)
    assert result.rejections[0].payload["code"] == "illegal"
    assert checker.calls == 1


def test_action_prompt_uses_payload_examples_and_finite_target_kinds() -> None:
    contract = action_contract(("wait", "invest"))
    assert '"amount": "100.00"' in contract and '"kind": "entity"' in contract
    assert '"quantity"' not in contract and '"$defs"' not in contract
    assert '"action": "invest"' in contract and '"action": "wait"' in contract
    assert '"action": string' not in contract
    assert '"citations": []' in contract and '"content": ""' in contract


@given(
    amount=st.integers(min_value=1, max_value=1000000),
    budget=st.integers(min_value=0, max_value=1000000),
)
@settings(max_examples=1000, deadline=None)
def test_admission_never_accepts_an_investment_over_its_snapshot_budget(amount, budget) -> None:
    state = with_state(resources={"budget": str(budget)})
    before = state.model_dump_json()
    result = validate_action(investor(str(amount)), profile(), state)
    assert result.accepted == (amount <= budget)
    assert state.model_dump_json() == before


@pytest.mark.parametrize("resource", ["attention", "headcount"])
def test_affordability_checks_non_cash_resources_too(resource) -> None:
    state = with_state(terms={"invest": ActionTerms(fixed={resource: "100"})})
    issue = failure(validate_action(investor(), profile(), state))
    assert issue.code == "unaffordable" and resource in issue.reason


async def test_runtime_refuses_unapproved_world_before_calling_the_model() -> None:
    router, models = build_router({}, llm_mode="live")
    agent = AgentFactory(LLMPipeline(router)).create(profile(), MemoryHandle())
    state = action_context()
    unapproved = with_state(world=state.world.model_copy(update={"approved_by_human": False}))
    with pytest.raises(ValueError, match="approved world"):
        await agent.turn(context().model_copy(update={"validation": unapproved}))
    assert not models


def test_amplification_cannot_publish_a_private_event() -> None:
    from app.domain.actions import Amplify

    persona = AgentProfile(
        agent_id=SCOPE.agent_id,
        name="Analyst",
        archetype="influencer",
        goals=("Share credible news",),
        action_set=("wait", "amplify"),
    )
    base = action_context()
    event = Event(
        id="private_news",
        round=0,
        actor_id=SCOPE.agent_id,
        visibility="private",
        summary="Not for the feed.",
    )
    state = with_state(
        world=base.world.model_copy(update={"agent_profiles": (persona,)}),
        terms={"amplify": ActionTerms()},
        events=(event,),
    )
    result = validate_action(
        Amplify(reason="Share", content="Amplify", target=EventTarget(id=event.id)), persona, state
    )
    assert failure(result).code == "target_visibility"
