"""The post-reflection policy can keep, append or replace, but cannot invent evidence."""

import json
from uuid import uuid4

import pytest
from app.agents.core_memory import update_core
from app.agents.graph.round import build_round_graph
from app.agents.graph.state import initial_state
from app.agents.middleware import LLMPipeline
from app.agents.tools import Tool, ToolBelt
from app.agents.tools.core_memory import CoreMemoryAppendArgs, CoreMemoryReplaceArgs
from app.domain.memory import CoreMemory
from app.llm.base import ChatResponse, Usage
from app.llm.errors import BudgetExhaustedError, CacheMissError

from tests.unit.test_llm_router import build_router
from tests.unit.test_round_graph import config, recording_turn
from tests.unit.test_semantic import source


class Caller:
    def __init__(self, plan):
        self.plan = plan
        self.calls = 0

    async def complete(self, *args, **kwargs):
        self.calls += 1
        if isinstance(self.plan, Exception):
            raise self.plan
        return ChatResponse(
            text=json.dumps(self.plan),
            model="test",
            provider="google",
            usage=Usage(input_tokens=0, output_tokens=0),
            latency_ms=0,
        )


def fixture():
    memory = source()
    return memory, CoreMemory(
        run_id=memory.run_id, agent_id=memory.agent_id, block="I buy payroll software."
    )


@pytest.mark.parametrize("operation", ["append", "replace"])
async def test_cited_edit_uses_the_matching_tool_and_keeps_evidence_in_audit_reason(operation):
    memory, core = fixture()
    calls = []

    async def apply(args):
        calls.append(args)
        return {"done": True}

    belt = ToolBelt(
        [
            Tool(
                name="core_memory_append",
                description="append",
                args=CoreMemoryAppendArgs,
                handler=apply,
            ),
            Tool(
                name="core_memory_replace",
                description="replace",
                args=CoreMemoryReplaceArgs,
                handler=apply,
            ),
        ]
    )
    result = await update_core(
        Caller(
            {
                "operation": operation,
                "content": "I will wait for the next offer.",
                "reason": "a" * 200,
                "cites": [str(memory.id)],
            }
        ),
        core=core,
        reflections=[memory],
        belt=belt,
    )
    assert result is not None and result.ok
    assert len(calls) == 1
    assert str(memory.id) in calls[0].reason
    assert len(calls[0].reason) <= 200
    assert isinstance(
        calls[0], CoreMemoryAppendArgs if operation == "append" else CoreMemoryReplaceArgs
    )


@pytest.mark.parametrize("invalid", ["unknown", "empty", "oversized"])
async def test_invalid_or_unsupported_edit_degrades_to_keep(invalid):
    memory, core = fixture()
    caller = Caller(
        {
            "operation": "replace",
            "content": "x" * 1001 if invalid == "oversized" else "I will wait.",
            "reason": "the evidence changed",
            "cites": [] if invalid == "empty" else [str(uuid4())],
        }
    )
    assert await update_core(caller, core=core, reflections=[memory], belt=ToolBelt([])) is None
    assert caller.calls == 3


async def test_keep_makes_no_tool_call_and_empty_reflection_makes_no_model_call():
    memory, core = fixture()
    caller = Caller({"operation": "keep", "reason": "nothing enduring changed"})
    assert await update_core(caller, core=core, reflections=[], belt=ToolBelt([])) is None
    assert caller.calls == 0
    assert await update_core(caller, core=core, reflections=[memory], belt=ToolBelt([])) is None
    assert caller.calls == 1


async def test_budget_failure_keeps_core_but_replay_misses_still_fail():
    memory, core = fixture()
    assert (
        await update_core(
            Caller(BudgetExhaustedError()), core=core, reflections=[memory], belt=ToolBelt([])
        )
        is None
    )
    with pytest.raises(CacheMissError):
        await update_core(
            Caller(CacheMissError()), core=core, reflections=[memory], belt=ToolBelt([])
        )


@pytest.mark.parametrize("invalid", ["run", "agent", "future"])
async def test_turn_refuses_foreign_or_future_core_memory(invalid):
    run_config = config(agents=1)

    class Reader:
        async def read_core_memory(self, *, run_id, agent_id):
            return CoreMemory(
                run_id=uuid4() if invalid == "run" else run_id,
                agent_id="rival" if invalid == "agent" else agent_id,
                updated_round=2 if invalid == "future" else 0,
                block="I wait for approval.",
            )

    router, _ = build_router({}, llm_mode="live")
    graph = build_round_graph(
        LLMPipeline(router), turn=recording_turn([]), core_memory_reader=Reader()
    )
    with pytest.raises(ValueError, match="core memory"):
        await graph.ainvoke(initial_state(run_config))
