"""Pure resolution: executable rules, effects, accounting and deterministic collisions."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest
from app.domain.actions import (
    ACTION_MODELS,
    ActionTerms,
    Buy,
    Churn,
    EntityTarget,
    Fine,
    Hire,
    Invest,
    Launch,
    LaunchFeature,
    Poach,
    Post,
    PriceChange,
)
from app.domain.events import Event, audience_for
from app.domain.referee import (
    RefereeConfig,
    RoundRequest,
    action_context,
    initial_state,
    resolve_round,
)
from app.domain.rules import (
    BudgetRule,
    CapacityRule,
    DiffusionRule,
    LegalRule,
    PricingRule,
    RuleBinding,
    rule_key,
)
from app.domain.world import (
    ARCHETYPE_ACTIONS,
    AgentProfile,
    Archetype,
    Entity,
    World,
    WorldRule,
)
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

RUN_ID = UUID(int=900)


def config(seed: int = 5) -> RefereeConfig:
    archetypes: dict[str, Archetype] = {
        "buyer_a": "customer_smb",
        "buyer_b": "customer_enterprise",
        "seller": "startup",
        "investor": "investor",
        "regulator": "regulator",
        "incumbent": "incumbent",
        "voice": "influencer",
        "press": "journalist",
    }
    profiles = tuple(
        AgentProfile(
            agent_id=actor,
            archetype=archetype,
            name=actor,
            goals=("Pursue sustainable growth",),
            resources={"budget": 100, "attention": 20, "headcount": 3},
            action_set=tuple(sorted(ARCHETYPE_ACTIONS[archetype])),
        )
        for actor, archetype in archetypes.items()
    )
    entities = tuple(
        Entity(
            name=name,
            type=kind,
            summary="A simulation entity",
            confidence=1,
            evidence="A reviewed simulation entity",
        )
        for name, kind in (("Vendor", "company"), ("Rival", "company"), ("Product", "product"))
    )
    world = World(
        id=UUID(int=901),
        scenario_id=UUID(int=902),
        version=1,
        entities=entities,
        agent_profiles=profiles,
        approved_by_human=True,
    )
    return RefereeConfig(
        run_id=RUN_ID,
        seed=seed,
        world=world,
        ownership={"Vendor": "seller", "Product": "seller", "Rival": "incumbent"},
        terms={
            p.agent_id: {name: ActionTerms(fixed={"attention": "1"}) for name in p.action_set}
            for p in profiles
        },
        holdings={"seller": {"Product": 2}},
        prices={"Product": "10.00", "Vendor": "10.00"},
        launched=("Product",),
        initial_events=(Event(id="news", round=0, actor_id="seller", summary="A public launch."),),
    )


def with_rule(base: RefereeConfig, rule, *, enforced_by="code") -> RefereeConfig:
    source = WorldRule(
        kind=rule.kind,
        statement=f"Apply reviewed {rule.kind} limits.",
        enforced_by=enforced_by,
        confidence=1,
        evidence="The approved scenario declares this limit.",
    )
    world = base.world.model_copy(update={"rules": (*base.world.rules, source)})
    return RefereeConfig.model_validate(
        base.model_dump()
        | {
            "world": world,
            "rules": (*base.rules, RuleBinding(rule_key=rule_key(source), constraint=rule)),
        }
    )


def request(*items: tuple[str, object], round_number=1) -> RoundRequest:
    return RoundRequest.model_validate(
        {
            "run_id": RUN_ID,
            "round_number": round_number,
            "actions": [{"agent_id": actor, "action": action} for actor, action in items],
        }
    )


def buy(quantity=1) -> Buy:
    return Buy(reason="Need seats", target=EntityTarget(id="Product"), quantity=quantity)


def invest(amount="10.00") -> Invest:
    return Invest(reason="Back growth", target=EntityTarget(id="Vendor"), amount=amount)


def test_trade_moves_stock_and_cash_at_the_authoritative_price() -> None:
    setup = config()
    before = initial_state(setup)
    original = before.model_dump_json()
    result = resolve_round(setup, before, request(("buyer_a", buy())))
    assert result.resolutions[0].accepted
    assert before.model_dump_json() == original
    assert result.state.balances["buyer_a"]["budget"] == 90
    assert result.state.balances["seller"]["budget"] == 110
    assert result.state.holdings["buyer_a"]["Product"] == 1
    assert result.state.holdings["seller"]["Product"] == 1
    assert result.state.balances["buyer_a"]["attention"] == 19
    assert sum(v["inventory"] for v in result.state.balances.values()) == 2
    assert sum(v["budget"] for v in result.state.balances.values()) == 800
    assert all(e.delta == e.after - e.before for e in result.resolutions[0].entries)
    assert result.events[0].visibility == "dm"
    assert audience_for(result.events[0], setup.world.agent_ids) == {"buyer_a", "seller"}


def test_hard_priority_changes_price_before_purchases_and_rechecks_affordability() -> None:
    setup = config()
    change = PriceChange(reason="New quote", target=EntityTarget(id="Product"), new_price="101")
    result = resolve_round(
        setup, initial_state(setup), request(("buyer_a", buy()), ("seller", change))
    )
    assert [r.agent_id for r in result.resolutions] == ["seller", "buyer_a"]
    assert result.state.prices["Product"] == 101
    assert result.resolutions[1].event.payload["code"] == "unaffordable"
    assert result.state.balances["buyer_a"]["budget"] == 100
    assert result.state.holdings["seller"]["Product"] == 2


def test_stock_collision_is_seeded_order_independent_and_no_loser_cost_is_charged() -> None:
    setup = config().model_copy(update={"holdings": {"seller": {"Product": 1}}})
    actions = request(("buyer_a", buy()), ("buyer_b", buy()))
    a = resolve_round(setup, initial_state(setup), actions)
    b = resolve_round(
        setup,
        initial_state(setup),
        actions.model_copy(update={"actions": tuple(reversed(actions.actions))}),
    )
    assert a == b
    assert sum(item.accepted for item in a.resolutions) == 1
    loser = next(item for item in a.resolutions if not item.accepted)
    assert loser.event.payload["code"] == "stock_exhausted"
    assert a.state.balances[loser.agent_id]["budget"] == 100
    assert a.state.balances[loser.agent_id]["attention"] == 20
    winners = set()
    for seed in range(16):
        changed = setup.model_copy(update={"seed": seed})
        result = resolve_round(changed, initial_state(changed), actions)
        winners.add(next(r.agent_id for r in result.resolutions if r.accepted))
    assert winners == {"buyer_a", "buyer_b"}


def test_cash_transfers_and_fines_are_atomic_and_not_minted() -> None:
    setup = config()
    result = resolve_round(setup, initial_state(setup), request(("investor", invest("25"))))
    assert result.state.balances["investor"]["budget"] == 75
    assert result.state.balances["seller"]["budget"] == 125
    fine = Fine(reason="Violation", target=EntityTarget(id="Vendor"), amount="200")
    result = resolve_round(setup, initial_state(setup), request(("regulator", fine)))
    assert not result.resolutions[0].accepted
    assert result.state.balances["seller"]["budget"] == 100
    assert result.state.balances["regulator"]["budget"] == 100
    fine = fine.model_copy(update={"amount": Decimal("40")})
    result = resolve_round(setup, initial_state(setup), request(("regulator", fine)))
    assert result.state.balances["seller"]["budget"] == 60
    assert result.state.balances["regulator"]["budget"] == 140


def test_hiring_poaching_and_churn_have_code_effects() -> None:
    setup = config()
    hired = resolve_round(
        setup, initial_state(setup), request(("seller", Hire(reason="Expand", count=2)))
    )
    assert hired.state.balances["seller"]["headcount"] == 5
    poach = Poach(reason="Recruit", target=EntityTarget(id="Vendor"), count=2)
    poached = resolve_round(setup, initial_state(setup), request(("incumbent", poach)))
    assert poached.state.balances["seller"]["headcount"] == 1
    assert poached.state.balances["incumbent"]["headcount"] == 5
    bought = resolve_round(setup, initial_state(setup), request(("buyer_a", buy())))
    churned = resolve_round(
        setup,
        bought.state,
        request(
            ("buyer_a", Churn(reason="Leave", target=EntityTarget(id="Product"))), round_number=2
        ),
    )
    assert churned.state.balances["buyer_a"]["inventory"] == 0
    assert churned.state.balances["buyer_a"]["budget"] == 90  # No invented refund.
    assert churned.state.holdings["seller"]["Product"] == 2


def test_every_code_rule_requires_the_exact_matching_binding() -> None:
    setup = with_rule(config(), BudgetRule(per_action="20"))
    with pytest.raises(ValidationError, match="needs an executable binding"):
        RefereeConfig.model_validate(setup.model_dump() | {"rules": ()})
    changed = setup.world.rules[0].model_copy(update={"statement": "A different limit."})
    with pytest.raises(ValidationError, match="exact reviewed rule"):
        RefereeConfig.model_validate(
            setup.model_dump() | {"world": setup.world.model_copy(update={"rules": (changed,)})}
        )
    with pytest.raises(ValidationError, match="wrong rule kind"):
        RefereeConfig.model_validate(
            setup.model_dump()
            | {
                "rules": (
                    RuleBinding(rule_key=setup.rules[0].rule_key, constraint=LegalRule(allow=True)),
                )
            }
        )


@pytest.mark.parametrize(
    "rule,actor,action,code",
    [
        (BudgetRule(per_action="5"), "investor", invest(), "budget_limit"),
        (CapacityRule(max_headcount=3), "seller", Hire(reason="Expand", count=1), "capacity_limit"),
        (LegalRule(allow=True, max_amount="5"), "investor", invest(), "illegal"),
        (LegalRule(allow=True, min_credibility="0.6"), "investor", invest(), "illegal"),
        (LegalRule(allow=True, allowed_targets=("Rival",)), "investor", invest(), "illegal"),
        (
            DiffusionRule(max_audience=2),
            "voice",
            Post(reason="Share", content="News"),
            "diffusion_limit",
        ),
        (
            PricingRule(minimum="1", maximum="9"),
            "seller",
            PriceChange(reason="Raise", target=EntityTarget(id="Product"), new_price="20"),
            "pricing_limit",
        ),
    ],
)
def test_all_five_rule_kinds_enforce_limits_without_partial_effects(
    rule, actor, action, code
) -> None:
    setup = with_rule(config(), rule)
    before = initial_state(setup)
    result = resolve_round(setup, before, request((actor, action)))
    [resolution] = result.resolutions
    assert not resolution.accepted and resolution.event.payload["code"] == code
    assert result.state.balances == before.balances and result.state.prices == before.prices
    assert not resolution.entries and not resolution.transfers


def test_shared_capacity_and_public_rate_limits_apply_across_actors() -> None:
    setup = with_rule(config(), CapacityRule(actions=("buy",), per_target_per_round=1))
    result = resolve_round(
        setup, initial_state(setup), request(("buyer_a", buy()), ("buyer_b", buy()))
    )
    assert sum(r.accepted for r in result.resolutions) == 1
    assert (
        next(r for r in result.resolutions if not r.accepted).event.payload["code"]
        == "capacity_limit"
    )
    setup = with_rule(config(), DiffusionRule(max_public_events_per_round=1))
    result = resolve_round(
        setup,
        initial_state(setup),
        request(
            ("buyer_a", Post(reason="Share", content="One")),
            ("voice", Post(reason="Share", content="Two")),
        ),
    )
    assert sum(r.accepted for r in result.resolutions) == 1
    assert (
        next(r for r in result.resolutions if not r.accepted).event.payload["code"]
        == "diffusion_limit"
    )


def test_missing_llm_legal_assessment_still_fails_closed() -> None:
    base = config()
    rule = WorldRule(
        kind="legal",
        statement="Permission needs review.",
        enforced_by="llm",
        confidence=1,
        evidence="Permission needs review.",
    )
    setup = base.model_copy(update={"world": base.world.model_copy(update={"rules": (rule,)})})
    result = resolve_round(setup, initial_state(setup), request(("investor", invest())))
    assert result.resolutions[0].event.payload["code"] == "legal_unresolved"


def test_public_outcomes_do_not_publish_private_reason_citations_or_balances() -> None:
    setup = config()
    action = Post(reason="PRIVATE PLAN", citations=("hidden_tag",), content="The public statement.")
    result = resolve_round(setup, initial_state(setup), request(("voice", action)))
    event = result.events[0]
    assert event.visibility == "public"
    assert "PRIVATE PLAN" not in event.model_dump_json()
    assert "hidden_tag" not in event.model_dump_json() and "balances" not in event.payload


def test_launch_and_feature_ownership_are_code_checked() -> None:
    setup = config().model_copy(update={"launched": ()})
    launch = Launch(reason="Release", content="Our release", target=EntityTarget(id="Product"))
    result = resolve_round(setup, initial_state(setup), request(("seller", launch)))
    assert "Product" in result.state.launched
    duplicate = resolve_round(setup, result.state, request(("seller", launch), round_number=2))
    assert duplicate.resolutions[0].event.payload["code"] == "already_launched"
    wrong = PriceChange(reason="Sabotage", target=EntityTarget(id="Product"), new_price="1")
    denied = resolve_round(setup, initial_state(setup), request(("incumbent", wrong)))
    assert denied.resolutions[0].event.payload["code"] == "not_owner"
    feature = LaunchFeature(
        reason="Feature", content="New export", target=EntityTarget(id="Product")
    )
    enhanced = resolve_round(setup, initial_state(setup), request(("incumbent", feature)))
    assert not enhanced.resolutions[0].accepted


def test_duplicate_actor_wrong_round_and_cross_run_requests_fail() -> None:
    with pytest.raises(ValidationError):
        request(("buyer_a", buy()), ("buyer_a", buy()))
    setup = config()
    for changed in (
        request(("buyer_a", buy()), round_number=2),
        request(("buyer_a", buy())).model_copy(update={"run_id": UUID(int=1)}),
    ):
        with pytest.raises(ValueError):
            resolve_round(setup, initial_state(setup), changed)


def test_admission_charges_current_price_and_resource_costs_cover_new_resources() -> None:
    setup = config()
    state = initial_state(setup)
    context = action_context(setup, state, "buyer_a", 1)
    assert context.prices["Product"] == 10
    terms = dict(setup.terms)
    terms["voice"] = {"post": ActionTerms(fixed={"attention": "1", "credibility": "0.05"})}
    setup = setup.model_copy(update={"terms": terms})
    result = resolve_round(setup, state, request(("voice", Post(reason="Share", content="News"))))
    assert result.state.balances["voice"]["credibility"] == Decimal("0.45")


@given(
    amount=st.integers(min_value=1, max_value=500),
    budget_limit=st.integers(min_value=0, max_value=200),
    stock=st.integers(min_value=0, max_value=4),
    quantity=st.integers(min_value=1, max_value=5),
    seed=st.integers(min_value=0, max_value=10000),
    legal_limit=st.integers(min_value=0, max_value=200),
    legal_allow=st.booleans(),
)
@settings(max_examples=1000, deadline=None)
def test_thousand_random_actions_never_apply_illegal_or_unaffordable_effects(
    amount, budget_limit, stock, quantity, seed, legal_limit, legal_allow
) -> None:
    setup = with_rule(config(seed), BudgetRule(per_action=str(budget_limit)))
    setup = with_rule(
        setup, LegalRule(actions=("invest",), allow=legal_allow, max_amount=str(legal_limit))
    )
    setup = setup.model_copy(update={"holdings": {"seller": {"Product": stock}}})
    before = initial_state(setup)
    result = resolve_round(
        setup,
        before,
        request(
            ("investor", invest(str(amount))),
            ("buyer_a", buy(quantity)),
            ("buyer_b", buy(quantity)),
        ),
    )
    assert all(
        value >= 0 for balances in result.state.balances.values() for value in balances.values()
    )
    assert sum(b["budget"] for b in result.state.balances.values()) == 800
    assert sum(b["inventory"] for b in result.state.balances.values()) == stock
    for resolution in result.resolutions:
        if not resolution.accepted:
            assert not resolution.entries and not resolution.transfers
        else:
            assert resolution.costs.get("budget", 0) <= min(100, budget_limit)
    assert result.state.balances["investor"]["budget"] == (
        100 - amount if legal_allow and amount <= min(100, budget_limit, legal_limit) else 100
    )


@pytest.mark.parametrize(
    "name",
    [model.model_fields["action"].default for model in ACTION_MODELS],
)
def test_every_action_resolves_through_a_real_code_path(name) -> None:
    from app.domain.actions import ActionDecision, AgentTarget, EventTarget

    setup = config()
    profile = next(p for p in setup.world.agent_profiles if name in p.action_set)
    model = next(m for m in ACTION_MODELS if m.model_fields["action"].default == name)
    payload = {"action": name, "reason": "A bounded valid intent"}
    if model.model_fields["content"].is_required():
        payload["content"] = "A recorded statement."
    target_field = model.model_fields.get("target")
    if target_field is not None:
        kind = (
            "agent"
            if target_field.annotation is AgentTarget
            else "event"
            if target_field.annotation is EventTarget
            else "entity"
        )
        target = (
            "seller"
            if kind == "agent"
            else "news"
            if kind == "event"
            else (
                "Product"
                if name
                in {"trial", "buy", "churn", "price_change", "launch", "launch_feature", "review"}
                else "Vendor"
            )
        )
        payload["target"] = {"kind": kind, "id": target}
    for field in ("quantity", "count", "rating"):
        if field in model.model_fields:
            payload[field] = 1
    for field in ("amount", "spend", "new_price"):
        if field in model.model_fields:
            payload[field] = "10.00"
    if name == "churn":
        setup = setup.model_copy(
            update={"holdings": {"seller": {"Product": 1}, profile.agent_id: {"Product": 1}}}
        )
    if name == "launch":
        setup = setup.model_copy(update={"launched": ()})
    if name == "launch_feature":
        setup = setup.model_copy(
            update={"ownership": {**setup.ownership, "Product": profile.agent_id}}
        )
    result = resolve_round(
        setup,
        initial_state(setup),
        request((profile.agent_id, ActionDecision.model_validate(payload).root)),
    )
    assert result.resolutions[0].accepted, result.resolutions[0].event.payload
    assert result.resolutions[0].event.payload["action"] == name


def test_round_budget_limits_include_counterparty_fines_and_prior_accepted_actions() -> None:
    setup = config()
    regulator = next(p for p in setup.world.agent_profiles if p.agent_id == "regulator")
    extra = regulator.model_copy(update={"agent_id": "regulator_b", "name": "Second regulator"})
    setup = setup.model_copy(
        update={
            "world": setup.world.model_copy(
                update={"agent_profiles": (*setup.world.agent_profiles, extra)}
            ),
            "terms": {**setup.terms, "regulator_b": setup.terms["regulator"]},
        }
    )
    setup = with_rule(setup, BudgetRule(actors=("seller",), per_round="50"))
    fine = Fine(reason="Violation", target=EntityTarget(id="Vendor"), amount="40")
    result = resolve_round(
        setup, initial_state(setup), request(("regulator", fine), ("regulator_b", fine))
    )
    assert sum(r.accepted for r in result.resolutions) == 1
    assert result.state.balances["seller"]["budget"] == 60
    assert (
        next(r for r in result.resolutions if not r.accepted).event.payload["code"]
        == "budget_limit"
    )


def test_rule_selectors_and_gross_cash_costs_are_honored() -> None:
    setup = with_rule(config(), LegalRule(actors=("investor",), actions=("invest",), allow=False))
    result = resolve_round(
        setup, initial_state(setup), request(("buyer_a", buy()), ("investor", invest()))
    )
    assert next(r for r in result.resolutions if r.agent_id == "buyer_a").accepted
    assert not next(r for r in result.resolutions if r.agent_id == "investor").accepted
    setup = with_rule(config(), BudgetRule(actors=("regulator",), per_action="5"))
    terms = {**setup.terms, "regulator": {"fine": ActionTerms(fixed={"budget": "6"})}}
    setup = setup.model_copy(update={"terms": terms})
    result = resolve_round(
        setup,
        initial_state(setup),
        request(("regulator", Fine(reason="Fine", target=EntityTarget(id="Vendor"), amount="40"))),
    )
    assert result.resolutions[0].event.payload["code"] == "budget_limit"
    assert result.state.balances["regulator"]["budget"] == 100


def test_a_reply_cannot_reference_a_different_action_not_visible_at_round_start() -> None:
    from app.domain.actions import EventTarget, Reply

    setup = config()
    change = PriceChange(reason="Requote", target=EntityTarget(id="Product"), new_price="11")
    future = resolve_round(setup, initial_state(setup), request(("seller", change))).events[0]
    reply = Reply(reason="Premature", content="We somehow knew", target=EventTarget(id=future.id))
    result = resolve_round(
        setup, initial_state(setup), request(("seller", change), ("buyer_a", reply))
    )
    assert result.resolutions[0].accepted
    assert result.resolutions[1].event.payload["code"] == "target_not_found"


def test_uncompiled_nonlegal_rules_are_not_silently_ignored() -> None:
    setup = config()
    rule = WorldRule(
        kind="budget",
        statement="A qualitative spending restriction.",
        enforced_by="llm",
        confidence=1,
        evidence="The source restricts spending.",
    )
    setup = setup.model_copy(update={"world": setup.world.model_copy(update={"rules": (rule,)})})
    result = resolve_round(setup, initial_state(setup), request(("investor", invest())))
    assert result.resolutions[0].event.payload["code"] == "rule_unresolved"
    assert result.state.balances["investor"]["budget"] == 100


def test_inventory_costs_consume_the_named_holding_without_creating_phantom_stock() -> None:
    from app.domain.actions import Campaign

    setup = config()
    setup = setup.model_copy(
        update={
            "terms": {**setup.terms, "seller": {"campaign": ActionTerms(fixed={"inventory": "1"})}}
        }
    )
    action = Campaign(
        reason="Promote", content="Promotional units", spend="5", target=EntityTarget(id="Product")
    )
    result = resolve_round(setup, initial_state(setup), request(("seller", action)))
    assert result.resolutions[0].accepted
    assert result.state.holdings["seller"]["Product"] == 1
    assert result.state.balances["seller"]["inventory"] == 1
    assert result.state.balances["seller"]["budget"] == 95


def test_tiebreak_is_reproducible_across_runs_and_does_not_depend_on_model_wording() -> None:
    setup = config().model_copy(update={"holdings": {"seller": {"Product": 1}}})
    actions = request(("buyer_a", buy()), ("buyer_b", buy()))
    a = resolve_round(setup, initial_state(setup), actions)
    other = setup.model_copy(update={"run_id": UUID(int=999)})
    changed = actions.model_copy(
        update={
            "run_id": other.run_id,
            "actions": tuple(
                item.model_copy(
                    update={
                        "action": item.action.model_copy(update={"reason": "Different wording"})
                    }
                )
                for item in actions.actions
            ),
        }
    )
    b = resolve_round(other, initial_state(other), changed)
    assert [(r.agent_id, r.tie_break, r.accepted) for r in a.resolutions] == [
        (r.agent_id, r.tie_break, r.accepted) for r in b.resolutions
    ]
    assert a.state.balances == b.state.balances
