"""Per-run budgets and the call context they are attributed to."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from app.domain.cost import LedgerEntry
from app.llm.base import ChatResponse, Usage
from app.llm.budget import BudgetGuard, CallContext, call_context, current_context
from app.llm.errors import BudgetExhaustedError
from app.llm.ledger import InMemoryLedger, entry_for_response
from app.llm.registry import MODEL_SPECS

SPEC = MODEL_SPECS["openai/gpt-oss-20b"]


def spend(run_id: object, tokens: int) -> LedgerEntry:
    return entry_for_response(
        task="persona_turn",
        spec=SPEC,
        response=ChatResponse(
            text="ok",
            model=SPEC.name,
            provider="groq",
            usage=Usage(input_tokens=tokens, output_tokens=0),
            latency_ms=1.0,
        ),
        attempts=1,
        failed_over=False,
        run_id=run_id,  # type: ignore[arg-type]
        agent_id=None,
        prompt_version=None,
    )


# -------------------------------------------------------------------- context


def test_the_default_context_is_empty() -> None:
    assert current_context() == CallContext()


def test_a_block_attributes_calls_to_a_run_and_agent() -> None:
    run = uuid4()
    with call_context(run_id=run, agent_id="investor_1"):
        assert current_context() == CallContext(run_id=run, agent_id="investor_1")
    assert current_context() == CallContext(), "the context must not leak out of the block"


def test_nesting_inherits_the_run_and_narrows_the_agent() -> None:
    run = uuid4()
    with call_context(run_id=run):
        with call_context(agent_id="regulator"):
            assert current_context() == CallContext(run_id=run, agent_id="regulator")
        assert current_context().agent_id is None


async def test_concurrent_tasks_do_not_see_each_other_s_context() -> None:
    """Agents deliberate in parallel; attribution must not bleed between them."""
    seen: dict[str, str | None] = {}

    async def turn(agent: str) -> None:
        with call_context(run_id=uuid4(), agent_id=agent):
            await asyncio.sleep(0)
            seen[agent] = current_context().agent_id

    await asyncio.gather(turn("a"), turn("b"), turn("c"))
    assert seen == {"a": "a", "b": "b", "c": "c"}


# --------------------------------------------------------------------- budget


async def test_calls_outside_a_run_are_never_blocked() -> None:
    guard = BudgetGuard(InMemoryLedger(), ceiling=10)
    await guard.check(None)  # world building happens before a run exists
    await guard.record(None, 1_000)


async def test_the_ceiling_is_enforced_before_a_provider_is_reached() -> None:
    run = uuid4()
    guard = BudgetGuard(InMemoryLedger(), ceiling=1_000)

    await guard.record(run, 600)
    await guard.check(run)  # still inside the budget
    assert await guard.remaining(run) == 400

    await guard.record(run, 500)
    with pytest.raises(BudgetExhaustedError) as caught:
        await guard.check(run)

    assert caught.value.retryable is False, "a spent budget will not refill on retry"
    assert caught.value.spent == 1_100
    assert caught.value.ceiling == 1_000
    assert caught.value.details["run_id"] == str(run)


async def test_spend_is_seeded_from_the_ledger_after_a_restart() -> None:
    run = uuid4()
    ledger = InMemoryLedger()
    await ledger.record(spend(run, 900))

    restarted = BudgetGuard(ledger, ceiling=1_000)
    assert await restarted.spent(run) == 900
    assert await restarted.remaining(run) == 100


async def test_replays_neither_spend_budget_nor_are_blocked_by_one() -> None:
    run = uuid4()
    ledger = InMemoryLedger()
    for _ in range(10):
        replayed = entry_for_response(
            task="persona_turn",
            spec=SPEC,
            response=ChatResponse(
                text="ok",
                model=SPEC.name,
                provider="groq",
                usage=Usage(input_tokens=5_000, output_tokens=0),
                latency_ms=0.0,
                metadata={"cache_hit": True},
            ),
            attempts=0,
            failed_over=False,
            run_id=run,
            agent_id=None,
            prompt_version=None,
        )
        await ledger.record(replayed)

    guard = BudgetGuard(ledger, ceiling=1_000)
    assert await guard.spent(run) == 0
    await guard.check(run)


async def test_one_warning_per_run_not_one_per_call(caplog: pytest.LogCaptureFixture) -> None:
    run = uuid4()
    guard = BudgetGuard(InMemoryLedger(), ceiling=1_000, warn_fraction=0.5)
    await guard.record(run, 600)

    for _ in range(5):
        await guard.check(run)

    assert run in guard._warned


async def test_runs_have_independent_budgets() -> None:
    guard = BudgetGuard(InMemoryLedger(), ceiling=1_000)
    first, second = uuid4(), uuid4()
    await guard.record(first, 1_000)

    with pytest.raises(BudgetExhaustedError):
        await guard.check(first)
    await guard.check(second)
