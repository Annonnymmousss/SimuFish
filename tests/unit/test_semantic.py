"""Distillation must not invent citations or turn inherited knowledge into evidence."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest
from app.agents.distill import distill
from app.agents.graph.round import build_round_graph
from app.agents.graph.state import initial_state
from app.agents.middleware import LLMPipeline
from app.domain.memory import Memory
from app.llm.errors import BudgetExhaustedError, CacheMissError
from langchain_core.messages import AIMessage

from tests.unit.test_llm_router import build_router
from tests.unit.test_round_graph import config, recording_turn, thread

MODEL = "gemini-3.5-flash-lite"


def source(**changes) -> Memory:
    return Memory.model_validate(
        {
            "id": uuid4(),
            "run_id": uuid4(),
            "agent_id": "buyer",
            "kind": "reflection",
            "text": "Beta's support mattered more than its price in this run.",
            "importance": 8,
            "round": 4,
            "valid_from": 4,
            "source_event_ids": ["event_1"],
            "dedupe_key": "source",
            **changes,
        }
    )


def reply(memories, *, cites=None):
    return AIMessage(
        content=json.dumps(
            {
                "facts": [
                    {
                        "text": "Previously, reliable support outweighed price for this buyer.",
                        "importance": 8,
                        "cites": cites
                        if cites is not None
                        else [str(memory.id) for memory in memories],
                    }
                ]
            }
        )
    )


async def test_distillation_carries_original_evidence_and_deduplicates_ids():
    first = source()
    second = source(source_event_ids=("event_1", "event_2"))
    router, _ = build_router({MODEL: [reply([first, first, second])]}, llm_mode="live")
    facts = await distill(LLMPipeline(router), [first, second])
    assert len(facts) == 1
    assert facts[0].source_memory_ids == (first.id, second.id)
    assert facts[0].source_event_ids == ("event_1", "event_2")


@pytest.mark.parametrize("memories", [[], [source(kind="semantic")], [source(source_event_ids=())]])
async def test_no_call_for_empty_inherited_or_uncitable_memories(memories):
    class NoCalls:
        async def complete(self, *args, **kwargs):
            raise AssertionError("must not call a provider")

    assert await distill(NoCalls(), memories) == ()


async def test_unknown_citation_is_repaired_before_export():
    memory = source()
    router, _ = build_router(
        {MODEL: [reply([], cites=[str(uuid4())]), reply([memory])]}, llm_mode="live"
    )
    facts = await distill(LLMPipeline(router), [memory])
    assert facts[0].source_memory_ids == (memory.id,)


async def test_unrepairable_citations_export_nothing():
    memory = source()
    bad = reply([], cites=[str(uuid4())])
    router, _ = build_router({MODEL: [bad, bad, bad]}, llm_mode="live")
    assert await distill(LLMPipeline(router), [memory]) == ()


async def test_an_inherited_id_cannot_be_cited_alongside_fresh_evidence():
    inherited, fresh = source(kind="semantic"), source()
    bad = reply([inherited])
    router, _ = build_router({MODEL: [bad, bad, bad]}, llm_mode="live")
    assert await distill(LLMPipeline(router), [inherited, fresh]) == ()


async def test_exhausted_budget_does_not_prevent_run_completion():
    class Exhausted:
        async def complete(self, *args, **kwargs):
            raise BudgetExhaustedError("spent")

    assert await distill(Exhausted(), [source()]) == ()


async def test_missing_replay_recording_is_still_a_regression():
    class Missing:
        async def complete(self, *args, **kwargs):
            raise CacheMissError("missing", model=None)

    with pytest.raises(CacheMissError):
        await distill(Missing(), [source()])


@pytest.mark.parametrize("carry", [False, True])
async def test_graph_prepares_before_any_turn_and_distils_only_at_completion(carry):
    calls: list[Any] = []

    class Lifecycle:
        async def prepare_run(self, **kwargs):
            calls.append(("prepare", kwargs))
            return 0

        async def finish_run(self, **kwargs):
            calls.append(("finish", kwargs))
            return 0

    async def turn(state):
        assert calls[0][0] == "prepare"
        calls.append(("turn", state["round"]))
        return await recording_turn([])(state)

    router, _ = build_router({}, llm_mode="live")
    graph = build_round_graph(LLMPipeline(router), turn=turn, semantic_memory=Lifecycle())
    run_config = config(agents=1, max_rounds=2)
    run_config["carry_memory"] = carry
    result = await graph.ainvoke(initial_state(run_config), config=thread())
    assert [call[0] for call in calls] == ["prepare", "turn", "turn", "finish"]
    assert calls[0][1]["carry_memory"] is carry
    assert calls[-1][1]["final_round"] == 2
    assert result["status"] == "completed"


async def test_carry_enabled_without_lifecycle_fails_before_turns():
    router, _ = build_router({}, llm_mode="live")
    calls: list[Any] = []
    graph = build_round_graph(LLMPipeline(router), turn=recording_turn(calls))
    run_config = config()
    run_config["carry_memory"] = True
    with pytest.raises(ValueError, match="requires a semantic"):
        await graph.ainvoke(initial_state(run_config), config=thread())
    assert calls == []
