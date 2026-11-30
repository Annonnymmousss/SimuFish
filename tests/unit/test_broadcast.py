"""Round metrics and social exposure follow deterministic referee outcomes."""

from decimal import Decimal
from uuid import UUID

import pytest
from app.domain.actions import Post, Wait
from app.domain.broadcast import RoundSnapshot, TokenUsage, batch_fingerprint, make_snapshot
from app.domain.cost import LedgerEntry
from app.domain.deliberation import AgentDeliberation, DeliberationBatch
from app.domain.referee import RoundRequest, Submission, initial_state, resolve_round
from app.domain.scheduling import Schedule, Selection
from app.domain.world import Resource
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.unit.test_referee import RUN_ID, buy, config


def batch_for(*items, round_number=1, source="model"):
    run = config()
    turns = tuple(
        AgentDeliberation(agent_id=a, round_number=round_number, proposal=action, source=source)
        for a, action in items
    )
    batch = DeliberationBatch(
        request=RoundRequest(
            run_id=run.run_id,
            round_number=round_number,
            actions=tuple(Submission(agent_id=t.agent_id, action=t.proposal) for t in turns),
        ),
        turns=turns,
    )
    schedule = Schedule(
        round_number=round_number,
        policy="round_robin",
        seed=run.seed,
        active_set_size=4,
        max_wait_rounds=8,
        fairness_threshold=5,
        selections=tuple(
            Selection(
                agent_id=a,
                reason="round_robin",
                waited_rounds=round_number,
                relevance=0,
                patience=0.5,
                score=0,
            )
            for a, _ in items
        ),
        cooling_down=(),
    )
    return batch, schedule


def entry(*, cached=False, run_id=RUN_ID, task="persona_turn"):
    return LedgerEntry(
        task=task,
        model="test",
        provider="test",
        outcome="cache_hit" if cached else "ok",
        input_tokens=10,
        output_tokens=5,
        latency_ms=1,
        cache_hit=cached,
        attempts=1,
        failed_over=False,
        cost_usd=0,
        estimated_usage=True,
        prompt_version="test@1",
        run_id=run_id,
    )


def totals(state):
    result: dict[Resource, Decimal] = {}
    for balances in state.balances.values():
        for resource, value in balances.items():
            result[resource] = result.get(resource, Decimal(0)) + value
    return result


def snapshot_for(batch, schedule, *, before=None, previous=None, usage=None):
    run = config()
    before = before or initial_state(run)
    resolved = resolve_round(run, before, batch.request)
    return make_snapshot(
        batch,
        schedule,
        resolved,
        before=before,
        roster=run.world.agent_ids,
        usage=usage or TokenUsage(),
        previous=previous,
    )


def test_trade_metrics_match_balances_and_dm_has_only_its_two_viewers():
    batch, schedule = batch_for(("buyer_a", buy()))
    snapshot = snapshot_for(batch, schedule)
    assert snapshot.metrics.resource_totals == totals(snapshot.result.state)
    assert snapshot.metrics.round_actions == snapshot.metrics.round_accepted == 1
    assert snapshot.metrics.round_rejected == 0
    assert snapshot.metrics.events_by_visibility == {"dm": 1}
    [audience] = snapshot.audiences
    assert audience.viewers == ("buyer_a", "seller") and audience.external_reach == 1
    assert snapshot.reach_by_actor["buyer_a"] == 1
    assert [(e.observer, e.actor, e.events) for e in snapshot.exposures] == [
        ("seller", "buyer_a", 1)
    ]
    assert snapshot.last_selected_rounds == snapshot.last_action_rounds == {"buyer_a": 1}
    assert snapshot.turns == batch.turns
    assert RoundSnapshot.model_validate_json(snapshot.model_dump_json()) == snapshot


def test_public_reach_is_unique_but_exposure_counts_increment_across_rounds():
    action = Post(reason="Announce", content="A public announcement.")
    batch, schedule = batch_for(("buyer_a", action))
    first = snapshot_for(batch, schedule)
    batch2, schedule2 = batch_for(("buyer_a", action), round_number=2)
    second = snapshot_for(batch2, schedule2, before=first.result.state, previous=first)
    assert first.reach_by_actor["buyer_a"] == second.reach_by_actor["buyer_a"] == 7
    assert len(first.exposures) == 7 and all(e.events == 2 for e in second.exposures)
    assert second.metrics.cumulative_events == second.metrics.cumulative_actions == 2
    assert second.metrics.actions_by_type == {"post": 2}
    assert second.metrics.resource_totals == totals(second.result.state)


def test_rejected_trade_records_only_private_outcome_and_no_resource_effect():
    batch, schedule = batch_for(("buyer_a", buy(quantity=100)))
    snapshot = snapshot_for(batch, schedule)
    assert snapshot.metrics.round_rejected == 1 and snapshot.metrics.round_accepted == 0
    assert snapshot.metrics.resource_totals == totals(initial_state(config()))
    assert snapshot.audiences[0].viewers == ("buyer_a",)
    assert not snapshot.exposures and snapshot.reach_by_actor["buyer_a"] == 0
    assert snapshot.result.events[0].summary != "The purchase succeeded."


def test_failed_wait_updates_selection_but_does_not_claim_a_completed_perception():
    batch, schedule = batch_for(("buyer_a", Wait(reason="Failed")), source="branch_error")
    snapshot = snapshot_for(batch, schedule)
    assert snapshot.metrics.round_failed_turns == 1
    assert snapshot.last_selected_rounds == {"buyer_a": 1}
    assert not snapshot.last_action_rounds
    assert not snapshot.exposures


def test_token_accounting_includes_cache_usage_without_billing_it():
    total = TokenUsage.of([entry(), entry(cached=True)])
    assert total.calls == 2 and total.cache_hits == 1 and total.estimated_calls == 2
    assert total.input_tokens == 20 and total.output_tokens == 10 and total.billable_tokens == 15
    assert total.since(TokenUsage.of([entry()])) == TokenUsage.of([entry(cached=True)])
    with pytest.raises(ValueError):
        TokenUsage().since(total)


def test_snapshot_usage_delta_and_input_immutability():
    batch, schedule = batch_for(("buyer_a", Wait(reason="Watching")))
    first = snapshot_for(batch, schedule, usage=TokenUsage.of([entry()]))
    original = first.model_dump_json()
    batch2, schedule2 = batch_for(("buyer_a", Wait(reason="Watching")), round_number=2)
    second = snapshot_for(
        batch2,
        schedule2,
        before=first.result.state,
        previous=first,
        usage=TokenUsage.of([entry(), entry(cached=True)]),
    )
    assert second.usage_round == TokenUsage.of([entry(cached=True)])
    assert first.model_dump_json() == original


def test_fingerprint_accepts_equivalent_batch_order_but_binds_schedule_metadata():
    batch, schedule = batch_for(("buyer_a", buy()), ("buyer_b", Wait(reason="Watching")))
    reversed_batch = DeliberationBatch(
        request=batch.request.model_copy(
            update={"actions": tuple(reversed(batch.request.actions))}
        ),
        turns=tuple(reversed(batch.turns)),
    )
    assert batch_fingerprint(batch, schedule) == batch_fingerprint(reversed_batch, schedule)
    changed = schedule.model_copy(update={"policy": "salience"})
    assert batch_fingerprint(batch, schedule) != batch_fingerprint(batch, changed)


@pytest.mark.parametrize(
    "change", ["wrong_run", "wrong_active", "wrong_previous", "missing_previous"]
)
def test_snapshot_refuses_misaligned_inputs(change):
    run = config()
    batch, schedule = batch_for(("buyer_a", buy()))
    before = initial_state(run)
    resolved = resolve_round(run, before, batch.request)
    if change == "wrong_run":
        before = before.model_copy(update={"run_id": UUID(int=1)})
    elif change == "wrong_active":
        schedule = schedule.model_copy(update={"selections": ()})
    elif change == "wrong_previous":
        before = before.model_copy(update={"round_number": 5})
    else:
        batch, schedule = batch_for(("buyer_a", buy()), round_number=2)
        before = resolved.state
        resolved = resolve_round(run, before, batch.request)
    with pytest.raises(ValueError):
        make_snapshot(
            batch, schedule, resolved, before=before, roster=run.world.agent_ids, usage=TokenUsage()
        )


@given(quantity=st.integers(1, 100), public=st.booleans())
@settings(max_examples=100)
def test_incremental_resource_metrics_match_an_independent_full_state_sum(quantity, public):
    action = (
        Post(reason="Announce", content="Product availability changed.")
        if public
        else Wait(reason="Watch")
    )
    batch, schedule = batch_for(("buyer_a", buy(quantity=quantity)), ("buyer_b", action))
    snapshot = snapshot_for(batch, schedule)
    assert snapshot.metrics.resource_totals == totals(snapshot.result.state)
    assert snapshot.metrics.round_accepted + snapshot.metrics.round_rejected == 2
    assert sum(snapshot.metrics.events_by_visibility.values()) == len(snapshot.result.events)
