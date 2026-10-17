"""Ledger entries and the cost rollup the API reports."""

from __future__ import annotations

from uuid import uuid4

import pytest
from app.domain.cost import LedgerEntry
from app.llm.base import ChatResponse, Usage
from app.llm.ledger import CostRollup, InMemoryLedger, entry_for_response, failure_entry
from app.llm.registry import MODEL_SPECS

GROQ = MODEL_SPECS["openai/gpt-oss-20b"]
FLASH = MODEL_SPECS["gemini-3.8-flash"]
RUN = uuid4()


def response(**overrides: object) -> ChatResponse:
    base: dict[str, object] = {
        "text": "ok",
        "model": GROQ.name,
        "provider": "groq",
        "usage": Usage(input_tokens=1_000, output_tokens=500),
        "latency_ms": 700.0,
        "finish_reason": "stop",
    }
    return ChatResponse(**{**base, **overrides})  # type: ignore[arg-type]


def entry(**overrides: object) -> LedgerEntry:
    return entry_for_response(
        task="persona_turn",
        spec=GROQ,
        response=response(**overrides),
        attempts=1,
        failed_over=False,
        run_id=RUN,
        agent_id="customer_1",
        prompt_version="persona.turn@abc123",
    )


def test_a_call_records_tokens_and_notional_cost() -> None:
    recorded = entry()
    assert recorded.outcome == "ok"
    assert recorded.total_tokens == 1_500
    assert recorded.billable_tokens == 1_500
    # 1000 in * 0.000075 + 500 out * 0.0003, per 1k tokens
    assert recorded.cost_usd == pytest.approx(GROQ.notional_cost_usd(1_000, 500))
    assert recorded.agent_id == "customer_1"


def test_a_replay_is_recorded_but_costs_nothing() -> None:
    """Hit rate and real spend must stay separable."""
    replayed = entry(metadata={"cache_hit": True})
    assert replayed.outcome == "cache_hit"
    assert replayed.cache_hit is True
    assert replayed.total_tokens == 1_500, "the tokens it would have cost are still recorded"
    assert replayed.billable_tokens == 0
    assert replayed.cost_usd == 0.0


def test_a_failure_records_zero_usage_rather_than_a_guess() -> None:
    failed = failure_entry(
        task="report",
        spec=FLASH,
        outcome="all_candidates_failed",
        attempts=4,
        run_id=RUN,
        agent_id=None,
        prompt_version=None,
    )
    assert (failed.input_tokens, failed.output_tokens, failed.cost_usd) == (0, 0, 0.0)
    assert failed.attempts == 4


def test_estimated_usage_is_carried_through() -> None:
    recorded = entry(usage=Usage(input_tokens=10, output_tokens=2, estimated=True))
    assert recorded.estimated_usage is True


# --------------------------------------------------------------------- rollup


def test_rollup_of_nothing_is_all_zeros() -> None:
    rollup = CostRollup.of([])
    assert (rollup.calls, rollup.total_tokens, rollup.cost_usd) == (0, 0, 0.0)
    assert rollup.cache_hit_rate == 0.0


def test_rollup_separates_calls_hits_and_failures() -> None:
    rollup = CostRollup.of(
        [
            entry(),
            entry(metadata={"cache_hit": True}),
            entry(metadata={"cache_hit": True}),
            failure_entry(
                task="judge",
                spec=FLASH,
                outcome="rate_limited",
                attempts=4,
                run_id=RUN,
                agent_id=None,
                prompt_version=None,
            ),
        ]
    )
    assert rollup.calls == 4
    assert rollup.cache_hits == 2
    assert rollup.failures == 1
    assert rollup.cache_hit_rate == 0.5
    assert rollup.total_tokens == 4_500  # three successful-or-replayed calls
    assert rollup.billable_tokens == 1_500, "only the live call is billable"


def test_rollup_breaks_tokens_down_by_model_and_task() -> None:
    rollup = CostRollup.of(
        [
            entry(),
            entry_for_response(
                task="report",
                spec=FLASH,
                response=response(model=FLASH.name, provider="google"),
                attempts=1,
                failed_over=True,
                run_id=RUN,
                agent_id=None,
                prompt_version=None,
            ),
        ]
    )
    assert rollup.by_model == {GROQ.name: 1_500, FLASH.name: 1_500}
    assert rollup.by_task == {"persona_turn": 1_500, "report": 1_500}
    # Gemini 3.8 Flash is an order of magnitude dearer than gpt-oss on Groq.
    assert rollup.cost_usd > GROQ.notional_cost_usd(1_000, 500) * 2


# ----------------------------------------------------------------------- sink


async def test_the_sink_scopes_queries_to_one_run() -> None:
    ledger = InMemoryLedger()
    other_run = uuid4()
    await ledger.record(entry())
    await ledger.record(entry(metadata={"cache_hit": True}))
    await ledger.record(
        entry_for_response(
            task="report",
            spec=GROQ,
            response=response(),
            attempts=1,
            failed_over=False,
            run_id=other_run,
            agent_id=None,
            prompt_version=None,
        )
    )

    assert len(await ledger.entries_for_run(RUN)) == 2
    assert await ledger.billable_tokens_for_run(RUN) == 1_500
    assert await ledger.billable_tokens_for_run(other_run) == 1_500
    assert await ledger.billable_tokens_for_run(uuid4()) == 0


def test_the_prompt_breakdown_accounts_for_every_token() -> None:
    """A breakdown whose parts do not sum to the total cannot be trusted."""
    attributed = entry()  # carries persona.turn@abc123
    unattributed = entry_for_response(
        task="report",
        spec=FLASH,
        response=response(model=FLASH.name, provider="google"),
        attempts=1,
        failed_over=False,
        run_id=RUN,
        agent_id=None,
        prompt_version=None,
    )
    rollup = CostRollup.of([attributed, unattributed])

    assert rollup.by_prompt_version == {"persona.turn@abc123": 1_500}
    assert rollup.unattributed_tokens == 1_500
    assert sum(rollup.by_prompt_version.values()) + rollup.unattributed_tokens == (
        rollup.total_tokens
    )
    # The other breakdowns are complete by construction; assert it so they stay that way.
    assert sum(rollup.by_model.values()) == rollup.total_tokens
    assert sum(rollup.by_task.values()) == rollup.total_tokens


def test_a_run_with_no_templates_reports_all_tokens_as_unattributed() -> None:
    rollup = CostRollup.of(
        [
            entry_for_response(
                task="persona_turn",
                spec=GROQ,
                response=response(),
                attempts=1,
                failed_over=False,
                run_id=RUN,
                agent_id=None,
                prompt_version=None,
            )
        ]
    )
    assert rollup.by_prompt_version == {}
    assert rollup.unattributed_tokens == rollup.total_tokens
