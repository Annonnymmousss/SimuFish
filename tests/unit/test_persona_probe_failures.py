"""Outages cannot become no-op core interventions or behavioral smoke observations."""

from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from app.agents.middleware import LLMPipeline
from app.agents.personas import AgentFactory, PersonaTurn
from app.domain.actions import Wait

from tests.evals import persona_benchmark as benchmark


async def test_smoke_stops_before_applying_provider_fallback(monkeypatch):
    turn = AsyncMock(
        return_value=PersonaTurn(
            proposal=Wait(reason="Provider unavailable"),
            source="provider_error",
            next_due_round=2,
            provider_failure="daily_quota_exhausted",
        )
    )
    monkeypatch.setattr(AgentFactory, "create", lambda *args, **kwargs: SimpleNamespace(turn=turn))
    with pytest.raises(RuntimeError, match="no behavioral observation"):
        await benchmark.trait_smoke(cast(LLMPipeline, object()))
    assert turn.await_count == 1


async def test_unavailable_core_planner_is_not_a_measured_keep(monkeypatch):
    profile = benchmark.profiles()[0]
    memory = benchmark.ProbeMemory(profile, benchmark.CASES[0]).memories[0]

    def fake_graph(pipeline, *, recall, write):
        async def invoke(state):
            await write([memory], {})
            return {"notes": []}

        return SimpleNamespace(ainvoke=invoke)

    monkeypatch.setattr(benchmark, "build_reflection_graph", fake_graph)
    monkeypatch.setattr(benchmark, "propose_core_edit", AsyncMock(return_value=None))
    with pytest.raises(RuntimeError, match="planner unavailable"):
        await benchmark.reflected_core(cast(LLMPipeline, object()), profile)
