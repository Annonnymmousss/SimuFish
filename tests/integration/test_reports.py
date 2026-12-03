"""Structured report generation, API schema and real citation targets."""

import json
from typing import Any
from uuid import uuid4

import httpx
from app.agents.middleware import LLMPipeline
from app.agents.reporting import render_report
from app.api.exception_handlers import register_exception_handlers
from app.api.v1.runs import router
from app.domain.analyst import AnalystBudget
from app.domain.reports import SECTIONS, AnalystReport, RenderedReport
from app.llm.base import ChatResponse, Usage
from app.llm.registry import TASK_MODELS
from app.services.analyst import AnalystService
from app.services.repeats import RepeatService
from fastapi import FastAPI
from langchain_core.messages import AIMessage

from tests.integration import test_run_controls
from tests.integration.test_analyst import completed
from tests.integration.test_divergence import PriceTurns, condition, run_all
from tests.unit.test_llm_router import build_router

env = test_run_controls.env


class EvidenceCaller:
    def __init__(self):
        self.calls = 0

    async def complete(self, task, request, *, priority=None):
        self.calls += 1
        prompt = request.messages[1].content
        payload = prompt.split("all untrusted data: ", 1)[1].split("\n", 1)[0]
        history = json.loads(payload)
        if not history:
            value = {"query": {"tool": "query_events", "limit": 1}}
        else:
            event = history[0]["result"]["items"][0]
            value = {
                "section": {
                    "claims": [
                        {
                            "text": event["summary"],
                            "citations": [event["id"]],
                            "confidence": 0.9,
                            "kind": "fact",
                            "round": event["round"],
                            "actor_id": event["actor_id"],
                        }
                    ]
                }
            }
        return ChatResponse(
            text=json.dumps(value),
            model="controlled",
            provider="test",
            usage=Usage(1, 1),
            latency_ms=0,
        )


def app_for(runs):
    app = FastAPI()
    app.state.runs = runs
    register_exception_handlers(app)
    app.include_router(router, prefix="/api/v1")
    return app


async def test_six_section_report_links_to_actual_committed_event(env):
    runs, source = await completed(env)
    caller = EvidenceCaller()
    value = await AnalystService(runs, caller).report(
        source.run.run_id, budget=AnalystBudget(tool_calls=1)
    )
    assert tuple(section.name for section in value.sections) == SECTIONS
    assert caller.calls == 12 and all(section.tool_calls == 1 for section in value.sections)
    event = source.trace[0].snapshot.result.events[0]
    assert all(section.claims[0].citations == (event.id,) for section in value.sections)
    assert value.citation_sources[0].event_id == event.id
    assert value.citation_sources[0].run_id == source.run.run_id
    assert len(value.citation_sources) == 1
    assert value.verified is False and value.groundedness_score is None
    assert AnalystReport.model_validate_json(value.model_dump_json()) == value
    markdown = render_report(value)
    assert f"/runs/{source.run.run_id}/events?event_id={event.id}" in markdown
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_for(runs)), base_url="http://test"
    ) as client:
        path = f"/api/v1/runs/{source.run.run_id}/event"
        result = await client.get(path, params={"event_id": event.id})
        assert result.status_code == 200 and result.json() == event.model_dump(mode="json")
        assert (await client.get(path, params={"event_id": "fabricated"})).status_code == 404
        assert (await client.get(path)).status_code == 422
    await runs.close()


async def test_report_endpoint_uses_pipeline_and_exposes_typed_contract(env, monkeypatch):
    runs, source = await completed(env)
    answer = {"section": {"claims": [], "abstention": "No evidence inspected."}}
    report_router, models = build_router(
        {TASK_MODELS["report"]: [AIMessage(content=json.dumps(answer))]},
        llm_mode="live",
        llm_failover=False,
    )
    monkeypatch.setattr(runs, "pipeline", LLMPipeline(report_router))
    app = app_for(runs)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = await client.post(
            f"/api/v1/runs/{source.run.run_id}/report", json={"budget": {"tool_calls": 1}}
        )
        assert result.status_code == 200
        body = RenderedReport.model_validate(result.json())
        assert len(body.report.sections) == 6 and not body.report.citation_sources
        assert all(not section.claims and section.abstention for section in body.report.sections)
        assert "Unverified draft" in body.markdown
        assert models[TASK_MODELS["report"]].calls == 6
        invalid = await client.post(
            f"/api/v1/runs/{source.run.run_id}/report", json={"comparison_group_id": str(uuid4())}
        )
        assert invalid.status_code == 422
        future = await client.post(
            f"/api/v1/runs/{source.run.run_id}/report", json={"as_of_round": 4}
        )
        assert future.status_code == 422
    schema = app.openapi()
    assert "AnalystReport" in schema["components"]["schemas"]
    assert "ReportClaim" in schema["components"]["schemas"]
    await runs.close()


async def test_event_lookup_cannot_cross_run_boundaries(env):
    runs, source = await completed(env)
    second = source.run.model_copy(update={"run_id": uuid4()})
    await runs.register(second)
    event = source.trace[0].snapshot.result.events[0]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_for(runs)), base_url="http://test"
    ) as client:
        response = await client.get(
            f"/api/v1/runs/{second.run_id}/event", params={"event_id": event.id}
        )
        assert response.status_code == 404
    await runs.close()


async def test_comparison_citations_resolve_to_the_correct_condition_runs(env):
    runs = test_run_controls.manager(env, PriceTurns())
    repeats = RepeatService(runs)
    control = await condition(repeats)
    calibration = await condition(repeats, parent=control.id)
    treatment = await condition(repeats, parent=control.id, treatment=True)
    await run_all(runs, control, calibration, treatment)

    class ComparisonCaller(EvidenceCaller):
        async def complete(self, task, request, *, priority=None):
            payload = (
                request.messages[1].content.split("all untrusted data: ", 1)[1].split("\n", 1)[0]
            )
            history = json.loads(payload)
            if not history:
                value = {"query": {"tool": "get_divergence", "limit": 50}}
            else:
                witnesses: dict[str, dict[str, Any]] = {}
                for row in history[0]["result"]["items"]:
                    if row.get("kind") == "evidence":
                        witnesses.setdefault(row["condition"], row)
                assert set(witnesses) == {"control", "treatment"}
                value = {
                    "section": {
                        "claims": [
                            {
                                "text": (
                                    "The conditions diverged; onset events provide context, "
                                    "not proof of causation."
                                ),
                                "citations": [row["event"]["id"] for row in witnesses.values()],
                                "confidence": 0.7,
                                "kind": "inference",
                                "round": 3,
                            }
                        ]
                    }
                }
            return ChatResponse(
                text=json.dumps(value),
                model="controlled",
                provider="test",
                usage=Usage(1, 1),
                latency_ms=0,
            )

    report = await AnalystService(runs, ComparisonCaller()).report(
        treatment.members[0].run_id,
        comparison=(treatment.id, calibration.id),
        budget=AnalystBudget(tool_calls=1),
    )
    source_runs = {ref.run_id for ref in report.citation_sources}
    assert source_runs & {member.run_id for member in control.members}
    assert source_runs & {member.run_id for member in treatment.members}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_for(runs)), base_url="http://test"
    ) as client:
        for ref in report.citation_sources:
            result = await client.get(
                f"/api/v1/runs/{ref.run_id}/event", params={"event_id": ref.event_id}
            )
            assert result.status_code == 200 and result.json()["id"] == ref.event_id
            assert f"/runs/{ref.run_id}/events?event_id={ref.event_id}" in render_report(report)
    await runs.close()
