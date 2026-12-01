"""Real committed receipts and scoped memory behind the Analyst tool loop."""

import json
from uuid import uuid4

import pytest
from app.core.errors import ConflictError
from app.domain.analyst import AnalystBudget, AnalystQuery
from app.domain.halting import HaltingConfig
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.infra.repositories.memories import MemoryRepository
from app.services.analyst import MAX_RESULT_CHARS, AnalystService, AnalystTools
from app.services.repeats import RepeatService

from tests.integration import test_run_controls
from tests.integration.test_divergence import PriceTurns, condition, run_all
from tests.integration.test_run_controls import manager
from tests.unit.test_analyst import Caller
from tests.unit.test_referee import config

# Register the shared fixture without importing a name shadowed by test parameters.
env = test_run_controls.env


async def completed(env, rounds=3):
    runs = manager(env)
    run = config()
    await runs.register(run, halting=HaltingConfig(max_rounds=rounds, convergence=False))
    report = await runs.work(run.run_id)
    return runs, report


async def test_tools_match_committed_events_actions_metrics_and_paginate(env):
    runs, report = await completed(env)
    tools = AnalystTools(runs.db, report)
    expected = [event for receipt in report.trace for event in receipt.snapshot.result.events]
    events, offset = [], 0
    while True:
        page = await tools.read(AnalystQuery(tool="query_events", offset=offset, limit=3))
        assert page["as_of_round"] == 3
        events.extend(page["items"])
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
    assert [event["id"] for event in events] == [event.id for event in expected]
    assert len({event["id"] for event in events}) == len(expected)
    assert all("payload" in event and "visibility" in event for event in events)
    assert all(len(json.dumps(event)) < MAX_RESULT_CHARS for event in events)
    filtered = await tools.read(
        AnalystQuery(tool="query_events", agent="seller", round_from=2, round_to=2)
    )
    assert filtered["items"] and all(
        row["actor_id"] == "seller" and row["round"] == 2 for row in filtered["items"]
    )
    public = await tools.read(AnalystQuery(tool="query_events", visibility="public"))
    assert all(event["visibility"] == "public" for event in public["items"])
    absent = await tools.read(AnalystQuery(tool="query_events", text="unobserved-unique-text"))
    assert absent["items"] == [] and absent["next_offset"] is None
    actions = await tools.read(
        AnalystQuery(tool="get_agent_actions", agent="seller", accepted=True)
    )
    assert actions["items"]
    assert all(
        row["accepted"] and row["event_id"] in {e.id for e in expected} for row in actions["items"]
    )
    prices = await tools.read(AnalystQuery(tool="get_metric_series", metric="price:Product"))
    assert [row["round"] for row in prices["items"]] == [1, 2, 3]
    assert all(row["value"] == str(report.final_state.prices["Product"]) for row in prices["items"])
    assert (await tools.read(AnalystQuery(tool="get_metric_series", metric="invented")))[
        "error"
    ] == "metric_not_observed"
    assert (await tools.read(AnalystQuery(tool="get_divergence")))[
        "error"
    ] == "comparison_not_configured"
    await runs.close()


async def test_historical_horizon_unknown_agents_and_read_only_service(env):
    runs, report = await completed(env)
    tools = AnalystTools(runs.db, report, as_of_round=1)
    events = await tools.read(AnalystQuery(tool="query_events", limit=50))
    assert events["items"] and all(row["round"] == 1 for row in events["items"])
    assert (await tools.read(AnalystQuery(tool="query_events", round_to=2)))[
        "error"
    ] == "round_outside_observed_horizon"
    assert (await tools.read(AnalystQuery(tool="search_memories", agent="outsider")))[
        "error"
    ] == "unknown_agent"
    with pytest.raises(ValueError, match="observed"):
        AnalystTools(runs.db, report, as_of_round=4)
    caller = Caller(
        [
            {"query": {"tool": "query_events", "limit": 2}},
            {"draft": "Observed events; draft remains unverified."},
        ]
    )
    draft = await AnalystService(runs, caller).draft(
        report.run.run_id, sections=("summary",), as_of_round=1
    )
    assert draft["verified"] is False and draft["as_of_round"] == 1
    section = draft["sections"][0]
    assert section["tool_calls"] == 1 and section["status"] == "draft"
    assert "Observed events" in section["text"]
    assert await runs.report(report.run.run_id) == report
    await runs.close()


async def test_memory_search_filters_before_pagination_and_never_changes_access(env):
    runs, report = await completed(env)
    scope = MemoryScope(run_id=report.run.run_id, agent_id="seller")

    def memory(scope, text, round_number, **extra):
        return Memory(
            id=uuid4(),
            run_id=scope.run_id,
            agent_id=scope.agent_id,
            kind="observation",
            text=text,
            importance=5,
            round=round_number,
            valid_from=0,
            dedupe_key=dedupe_key(scope.agent_id, (), text),
            **extra,
        )

    records = [
        memory(scope, "needle literal 100%_match", 1),
        memory(scope, "needle second", 2),
        memory(scope, "needle future", 3),
        memory(scope, "needle expired", 1, valid_to=2),
        memory(scope, "unmatched distractor", 2),
    ]
    other_agent = memory(MemoryScope(run_id=scope.run_id, agent_id="buyer_a"), "needle private", 1)
    other_run = memory(MemoryScope(run_id=uuid4(), agent_id="seller"), "needle other run", 1)
    async with runs.db.session() as session:
        await MemoryRepository(session, scope).add(records)
        await MemoryRepository(session, other_agent.scope).add([other_agent])
        await MemoryRepository(session, other_run.scope).add([other_run])
        await session.commit()
    tools = AnalystTools(runs.db, report, as_of_round=2)
    first = await tools.read(
        AnalystQuery(tool="search_memories", agent="seller", text="needle", limit=1)
    )
    second = await tools.read(
        AnalystQuery(
            tool="search_memories",
            agent="seller",
            text="needle",
            limit=1,
            offset=first["next_offset"],
        )
    )
    assert [first["items"][0]["id"], second["items"][0]["id"]] == [
        str(records[1].id),
        str(records[0].id),
    ]
    assert second["next_offset"] is None
    literal = await tools.read(
        AnalystQuery(tool="search_memories", agent="seller", text="100%_match")
    )
    assert [row["id"] for row in literal["items"]] == [str(records[0].id)]
    recent = await tools.read(
        AnalystQuery(tool="search_memories", agent="seller", text="needle", round_from=2)
    )
    assert [row["id"] for row in recent["items"]] == [str(records[1].id)]
    async with runs.db.session() as session:
        repo = MemoryRepository(session, scope)
        for record in records:
            stored = await repo.get(record.id)
            assert stored is not None
            assert stored == record.model_copy(update={"ingested_at": stored.ingested_at})
    await runs.close()


async def test_calibrated_comparison_is_bound_to_run_and_carries_both_sides(env):
    runs = manager(env, PriceTurns())
    repeats = RepeatService(runs)
    control = await condition(repeats)
    calibration = await condition(repeats, parent=control.id)
    treatment = await condition(repeats, parent=control.id, treatment=True)
    await run_all(runs, control, calibration, treatment)
    caller = Caller(
        [
            {"query": {"tool": "get_divergence", "limit": 50}},
            {"draft": "Calibrated difference observed; causal interpretation needs review."},
        ]
    )
    draft = await AnalystService(runs, caller).draft(
        treatment.members[0].run_id,
        sections=("counterfactual",),
        comparison=(treatment.id, calibration.id),
        budget=AnalystBudget(tool_calls=1),
    )
    page = draft["sections"][0]["evidence"][0]["result"]
    assert page["items"][0]["interpretation"] == "intervention_divergence"
    assert page["items"][0]["detection"]["first_round"] == 2
    assert {row["condition"] for row in page["items"][1:]} == {"control", "treatment"}
    # Historical reports cannot see a comparison computed using future rounds.
    historical = Caller(
        [
            {"query": {"tool": "get_divergence"}},
            {"draft": "Unavailable at this horizon."},
        ]
    )
    result = await AnalystService(runs, historical).draft(
        treatment.members[0].run_id,
        as_of_round=1,
        sections=("counterfactual",),
        comparison=(treatment.id, calibration.id),
    )
    assert (
        result["sections"][0]["evidence"][0]["result"]["error"]
        == "comparison_unavailable_at_historical_horizon"
    )
    unrelated = config().model_copy(update={"run_id": uuid4()})
    await runs.register(unrelated)
    with pytest.raises(ConflictError, match="does not include"):
        await AnalystService(runs, Caller([])).draft(
            unrelated.run_id, comparison=(treatment.id, calibration.id)
        )
    assert "caveat" in json.dumps(page)
    await runs.close()
