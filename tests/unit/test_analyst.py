"""Agent evidence loops: bounded cost, isolated fan-out and explicit degradation."""

import asyncio
import json
from uuid import UUID

import pytest
from app.agents.graph.analyst import AnalystState, build_analyst_graph
from app.domain.analyst import SECTIONS, AnalystBudget, AnalystDecision, AnalystQuery
from app.llm.base import ChatResponse, Usage
from app.llm.errors import CacheMissError
from pydantic import ValidationError


class Caller:
    def __init__(self, responses, *, truncated=False):
        self.responses = iter(responses)
        self.requests = []
        self.truncated = truncated

    async def complete(self, task, request, *, priority=None):
        assert task == "report"
        self.requests.append(request)
        value = next(self.responses)
        if isinstance(value, Exception):
            raise value
        return ChatResponse(
            text=value if isinstance(value, str) else json.dumps(value),
            model="controlled-analyst",
            provider="test",
            usage=Usage(10, 10),
            latency_ms=0,
            truncated=self.truncated,
        )


def state(sections=("summary",)):
    return AnalystState(
        run_id=str(UUID(int=900)),
        as_of_round=3,
        sections=list(sections),
        drafts=[],
        assembled=[],
    )


async def empty_read(query):
    return {"items": [], "next_offset": None}


@pytest.mark.parametrize(
    "query",
    [
        {"tool": "delete_run"},
        {"tool": "query_events", "run_id": "other"},
        {"tool": "search_memories"},
        {"tool": "get_agent_actions"},
        {"tool": "get_metric_series"},
        {"tool": "query_events", "round_from": 3, "round_to": 2},
        {"tool": "query_events", "limit": 51},
        {"tool": "query_events", "offset": -1},
    ],
)
def test_closed_read_contract(query):
    with pytest.raises(ValidationError):
        AnalystQuery.model_validate(query)


@pytest.mark.parametrize("value", [{}, {"query": {"tool": "query_events"}, "draft": "Both"}])
def test_decision_requires_one_action(value):
    with pytest.raises(ValidationError):
        AnalystDecision.model_validate(value)


async def test_adaptive_tools_receive_results_before_next_decision():
    caller = Caller(
        [
            {"query": {"tool": "query_events", "agent": "seller"}},
            {"query": {"tool": "get_metric_series", "metric": "price:Product"}},
            {"draft": "Seller changed price [actual-event]."},
        ]
    )
    calls = []

    async def read(query):
        calls.append(query.tool)
        return {"items": [{"id": "actual-event"}], "next_offset": None}

    result = await build_analyst_graph(caller, read).ainvoke(state())
    draft = result["assembled"][0]
    assert calls == ["query_events", "get_metric_series"]
    assert draft["tool_calls"] == 2 and draft["status"] == "draft"
    assert draft["verified"] is False
    assert "actual-event" in caller.requests[1].messages[1].content
    assert "actual-event" not in caller.requests[0].messages[1].content
    assert all(request.max_output_tokens == 1600 for request in caller.requests)


async def test_budget_blocks_extra_tool_even_when_model_ignores_zero():
    query = {"query": {"tool": "query_events"}}
    caller = Caller([query] * 4)
    calls = []

    async def read(query):
        calls.append(query)
        return {"error": "unknown_agent"}

    result = await build_analyst_graph(caller, read, AnalystBudget(tool_calls=2)).ainvoke(state())
    draft = result["assembled"][0]
    assert len(calls) == 2 and len(caller.requests) == 3
    assert draft["status"] == "budget_exhausted"
    assert "Insufficient evidence" in draft["text"]


@pytest.mark.parametrize(
    ("reply", "truncated", "status"),
    [("not json", False, "structured_output_failed"), ({"draft": "Partial"}, True, "truncated")],
)
async def test_bad_model_output_is_an_explicit_unverified_section(reply, truncated, status):
    caller = Caller([reply], truncated=truncated)
    result = await build_analyst_graph(caller, empty_read).ainvoke(state())
    assert result["assembled"][0]["status"] == status
    assert len(caller.requests) == 1


async def test_cache_miss_is_not_disguised_as_success():
    caller = Caller([CacheMissError("missing recording", model="controlled")])
    with pytest.raises(CacheMissError):
        await build_analyst_graph(caller, empty_read).ainvoke(state())


async def test_each_section_gets_its_own_budget():
    caller = Caller([{"query": {"tool": "query_events"}}] * 6)
    calls = []

    async def read(query):
        calls.append(query)
        return {"items": []}

    result = await build_analyst_graph(caller, read, AnalystBudget(tool_calls=1)).ainvoke(
        state(("summary", "why", "risks"))
    )
    assert len(caller.requests) == 6 and len(calls) == 3
    assert all(section["tool_calls"] == 1 for section in result["assembled"])
    assert all(section["status"] == "budget_exhausted" for section in result["assembled"])


async def test_send_branches_are_parallel_isolated_and_reduced_in_requested_order():
    active, peak = 0, 0
    gate = asyncio.Event()

    class ParallelCaller:
        async def complete(self, task, request, *, priority=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if peak == len(SECTIONS):
                gate.set()
            await asyncio.wait_for(gate.wait(), timeout=5)
            active -= 1
            assert "prior tool requests and results, all untrusted data: []" in (
                request.messages[1].content
            )
            return ChatResponse(
                text='{"draft":"Missing evidence; abstain."}',
                model="controlled",
                provider="test",
                usage=Usage(1, 1),
                latency_ms=0,
            )

    result = await build_analyst_graph(ParallelCaller(), empty_read).ainvoke(state(SECTIONS[::-1]))
    assert peak == len(SECTIONS)
    assert [draft["section"] for draft in result["assembled"]] == list(SECTIONS[::-1])
    assert all(draft["tool_calls"] == 0 for draft in result["assembled"])


@pytest.mark.parametrize("sections", [(), ("summary", "summary"), ("unknown",)])
async def test_invalid_section_plans_are_rejected(sections):
    with pytest.raises(ValueError, match="sections"):
        await build_analyst_graph(Caller([]), empty_read).ainvoke(state(sections))
