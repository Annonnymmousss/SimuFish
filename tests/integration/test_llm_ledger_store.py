"""The persisted ledger and the cost endpoint it feeds."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from app.core.config import Settings
from app.domain.broadcast import TokenUsage
from app.domain.cost import LedgerEntry
from app.infra.db import Database
from app.infra.repositories.llm_ledger import PostgresLedger
from app.llm.base import ChatResponse, Usage
from app.llm.budget import BudgetGuard
from app.llm.errors import BudgetExhaustedError
from app.llm.ledger import CostRollup, entry_for_response
from app.llm.registry import MODEL_SPECS
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration

SPEC = MODEL_SPECS["openai/gpt-oss-20b"]


def _record(database: Settings, item: LedgerEntry) -> None:
    """Write one ledger row from a sync test (the TestClient owns its own loop)."""

    async def go() -> None:
        db = Database(database.database_url, pool_size=1, max_overflow=0)
        try:
            await PostgresLedger(db).record(item)
        finally:
            await db.dispose()

    asyncio.run(go())


@pytest.fixture
async def ledger(database: Settings):
    db = Database(database.database_url, pool_size=2, max_overflow=0)
    try:
        yield PostgresLedger(db)
    finally:
        await db.dispose()


def entry(
    run_id: object,
    *,
    tokens: int = 100,
    cache_hit: bool = False,
    prompt_version: str | None = "persona.turn@abc123",
    structured_attempt: int | None = None,
) -> LedgerEntry:
    return entry_for_response(
        task="persona_turn",
        spec=SPEC,
        response=ChatResponse(
            text="ok",
            model=SPEC.name,
            provider="groq",
            usage=Usage(input_tokens=tokens, output_tokens=0),
            latency_ms=12.5,
            metadata={"cache_hit": True} if cache_hit else {},
        ),
        attempts=1,
        failed_over=False,
        run_id=run_id,  # type: ignore[arg-type]
        agent_id="customer_1",
        prompt_version=prompt_version,
        structured_attempt=structured_attempt,
    )


async def test_entries_round_trip_and_stay_scoped_to_their_run(ledger: PostgresLedger) -> None:
    run, other = uuid4(), uuid4()
    await ledger.record(entry(run, tokens=120))
    await ledger.record(entry(run, tokens=80, cache_hit=True))
    await ledger.record(entry(other, tokens=500))

    entries = await ledger.entries_for_run(run)
    assert [e.input_tokens for e in entries] == [120, 80]
    assert [e.outcome for e in entries] == ["ok", "cache_hit"]
    assert entries[0].agent_id == "customer_1"
    assert entries[0].prompt_version == "persona.turn@abc123"

    rollup = CostRollup.of(entries)
    assert rollup.total_tokens == 200
    assert rollup.billable_tokens == 120, "the replay is not billable"
    assert rollup.cache_hit_rate == 0.5


async def test_billable_total_is_summed_by_the_database(ledger: PostgresLedger) -> None:
    run = uuid4()
    await ledger.record(entry(run, tokens=300))
    await ledger.record(entry(run, tokens=900, cache_hit=True))

    assert await ledger.billable_tokens_for_run(run) == 300
    assert await ledger.billable_tokens_for_run(uuid4()) == 0


async def test_usage_totals_summed_in_sql_match_the_python_rollup(
    ledger: PostgresLedger,
) -> None:
    """`usage_for_run` replaced loading every entry twice a round; it must agree."""
    run = uuid4()
    await ledger.record(entry(run, tokens=300))
    await ledger.record(entry(run, tokens=900, cache_hit=True))
    await ledger.record(replace(entry(run, tokens=40), output_tokens=7, estimated_usage=True))
    await ledger.record(entry(uuid4(), tokens=5_000))

    usage = await ledger.usage_for_run(run)
    assert usage == TokenUsage.of(await ledger.entries_for_run(run))
    assert (usage.calls, usage.billable_tokens, usage.cache_hits) == (3, 347, 1)
    assert usage.estimated_calls == 1
    assert await ledger.usage_for_run(uuid4()) == TokenUsage()


async def test_a_restarted_budget_guard_picks_up_the_spend(ledger: PostgresLedger) -> None:
    """The point of persisting the ledger: a restart cannot reset a run's budget."""
    run = uuid4()
    await ledger.record(entry(run, tokens=950))

    guard = BudgetGuard(ledger, ceiling=1_000)
    assert await guard.spent(run) == 950
    await guard.check(run)

    await ledger.record(entry(run, tokens=100))
    restarted = BudgetGuard(ledger, ceiling=1_000)
    with pytest.raises(BudgetExhaustedError):
        await restarted.check(run)


async def test_calls_outside_a_run_are_recorded_without_a_run_id(
    ledger: PostgresLedger,
) -> None:
    await ledger.record(entry(None))
    assert await ledger.entries_for_run(uuid4()) == []


def test_the_cost_endpoint_reports_zeros_for_an_unused_run(client: TestClient) -> None:
    run = uuid4()
    body = client.get(f"/api/v1/runs/{run}/cost").json()

    assert body["run_id"] == str(run)
    assert (body["calls"], body["total_tokens"], body["notional_cost_usd"]) == (0, 0, 0.0)
    assert body["budget"]["exhausted"] is False
    assert body["budget"]["remaining"] == body["budget"]["ceiling"]


def test_the_cost_endpoint_rolls_up_recorded_calls(client: TestClient, database: Settings) -> None:
    run = uuid4()
    _record(database, entry(run, tokens=1_000))
    _record(database, entry(run, tokens=400, cache_hit=True))

    body = client.get(f"/api/v1/runs/{run}/cost").json()
    assert body["calls"] == 2
    assert body["cache_hits"] == 1
    assert body["cache_hit_rate"] == 0.5
    assert body["total_tokens"] == 1_400
    assert body["billable_tokens"] == 1_000
    assert body["notional_cost_usd"] > 0
    assert body["tokens_by_model"] == {SPEC.name: 1_400}
    assert body["tokens_by_task"] == {"persona_turn": 1_400}
    assert body["tokens_by_prompt_version"] == {"persona.turn@abc123": 1_400}
    assert body["unattributed_tokens"] == 0
    assert body["budget"]["spent"] == 1_000


def test_the_cost_endpoint_separates_unattributed_spend(
    client: TestClient, database: Settings
) -> None:
    """Every token is accounted for: by prompt version, or explicitly as unattributed."""
    run = uuid4()
    _record(database, entry(run, tokens=600))
    _record(database, entry(run, tokens=400, prompt_version=None))

    body = client.get(f"/api/v1/runs/{run}/cost").json()
    assert body["tokens_by_prompt_version"] == {"persona.turn@abc123": 600}
    assert body["unattributed_tokens"] == 400
    assert (
        sum(body["tokens_by_prompt_version"].values()) + body["unattributed_tokens"]
        == (body["total_tokens"])
    )


def test_the_cost_endpoint_reports_structured_output_health(
    client: TestClient, database: Settings
) -> None:
    """Two structured calls, one of which needed a repair, is a 50% first-pass rate."""
    run = uuid4()
    _record(database, entry(run, structured_attempt=1))
    _record(database, entry(run, structured_attempt=1))
    _record(database, entry(run, structured_attempt=2))

    body = client.get(f"/api/v1/runs/{run}/cost").json()
    assert body["structured_calls"] == 2
    assert body["structured_first_pass_rate"] == 0.5


def test_structured_attempt_round_trips_through_postgres(
    client: TestClient, database: Settings
) -> None:
    run = uuid4()
    _record(database, entry(run, structured_attempt=2))
    body = client.get(f"/api/v1/runs/{run}/cost").json()
    assert body["structured_calls"] == 0, "an attempt-2 row is a repair, not a new call"


def test_an_invalid_run_id_is_a_validation_error(client: TestClient) -> None:
    response = client.get("/api/v1/runs/not-a-uuid/cost")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "request_validation_error"
