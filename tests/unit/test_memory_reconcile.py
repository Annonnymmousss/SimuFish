"""The two model-backed decisions in the write path, and what they do when the
model misbehaves or is unavailable.

Both have a failure mode worse than a wrong answer. A batch of importance scores
that does not line up with its observations attaches every subsequent score to
the wrong memory — confidently mislabelled rather than merely misjudged. A
reconciliation that says UPDATE without naming a target either retires nothing
(and the agent holds two prices) or retires the wrong row. So the semantic
checks, not the happy paths, are what these tests are mostly about.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest
from app.agents.importance import BatchImportanceScorer, heuristic
from app.agents.middleware import LLMPipeline
from app.agents.reconcile import LLMReconciler
from app.domain.memory import Memory
from langchain_core.messages import AIMessage

from tests.unit.test_llm_router import build_router

RUN = uuid4()


def reply(payload: dict[str, Any]) -> AIMessage:
    return AIMessage(content=json.dumps(payload))


def pipeline_for(script: list[Any], model: str = "gemini-3.5-flash-lite") -> LLMPipeline:
    router, _ = build_router({model: script}, llm_mode="live")
    return LLMPipeline(router)


def scores(*values: int) -> AIMessage:
    return reply(
        {
            "scores": [
                {"score": value, "reason": f"this changes what the buyer will pay, item {index}"}
                for index, value in enumerate(values)
            ]
        }
    )


def memory(text: str, round_number: int = 3) -> Memory:
    return Memory(
        id=uuid4(),
        run_id=RUN,
        agent_id="buyer_1",
        kind="observation",
        text=text,
        importance=5,
        round=round_number,
        valid_from=round_number,
        dedupe_key=f"key-{text[:20]}",
    )


# ------------------------------------------------------------ batch importance


async def test_a_batch_comes_back_aligned_with_its_observations() -> None:
    scorer = BatchImportanceScorer(pipeline_for([scores(8, 2, 5)]))

    result = await scorer.score("smb_buyer", ["first", "second", "third"])

    assert [entry.score for entry in result] == [8, 2, 5]


async def test_a_batch_of_the_wrong_length_is_repaired_rather_than_accepted() -> None:
    """The check that matters most here: a model that merges two similar
    observations shifts every score after it onto the wrong memory, and nothing
    downstream could detect that."""
    scorer = BatchImportanceScorer(pipeline_for([scores(8, 2), scores(8, 2, 5)]))

    result = await scorer.score("smb_buyer", ["first", "second", "third"])

    assert len(result) == 3
    assert [entry.score for entry in result] == [8, 2, 5]


async def test_a_model_that_will_not_align_degrades_to_heuristics_of_the_right_length() -> None:
    """The fallback has to be the right *length* or the caller's zip raises
    instead of degrading — which would turn a bad score into a failed round."""
    scorer = BatchImportanceScorer(
        pipeline_for([scores(1), scores(1), scores(1), scores(1)]), max_repairs=2
    )

    result = await scorer.score("smb_buyer", ["first", "second", "third"])

    assert len(result) == 3
    assert all("heuristic" in entry.reason for entry in result)


async def test_an_empty_round_asks_nothing() -> None:
    scorer = BatchImportanceScorer(pipeline_for([]))

    assert await scorer.score("smb_buyer", []) == []


def test_the_heuristic_keeps_memories_ordered_rather_than_all_equal() -> None:
    """A run whose scoring model is unavailable should produce memory that retrieval can
    rank. Giving everything a 5 would remove the signal entirely."""
    own = heuristic("I did this: cut the price to 900 INR")
    dull = heuristic("The weather was mild")

    assert own.score > dull.score
    assert 1 <= dull.score <= 8
    assert "heuristic" in own.reason, "and it says so, so the inspector can tell"


def test_the_heuristic_notices_numbers_because_a_changed_value_is_actionable() -> None:
    assert heuristic("Beta moved its price to 900").score > heuristic("Beta changed tack").score


# --------------------------------------------------------------- reconciliation


async def test_a_changed_value_is_an_update_against_the_memory_it_replaces() -> None:
    held = memory("Beta Payroll charges 1,100 INR per seat.")
    reconciler = LLMReconciler(
        pipeline_for([reply({"decision": "UPDATE", "target": 1, "reason": "price moved to 900"})])
    )

    decision = await reconciler.decide("Beta Payroll charges 900 INR per seat.", [(held, 0.08)])

    assert decision.decision == "UPDATE"
    assert decision.target_id == held.id, "resolved to a row that was actually shown"
    assert "900" in decision.reason


async def test_an_update_without_a_target_is_repaired() -> None:
    """A replacement that does not say what it replaces cannot be applied, and
    silently downgrading it to ADD would leave the agent holding both prices."""
    held = memory("Beta Payroll charges 1,100 INR per seat.")
    reconciler = LLMReconciler(
        pipeline_for(
            [
                reply({"decision": "UPDATE", "reason": "the price moved recently"}),
                reply({"decision": "UPDATE", "target": 1, "reason": "price moved to 900"}),
            ]
        )
    )

    decision = await reconciler.decide("Beta charges 900 INR.", [(held, 0.08)])

    assert decision.decision == "UPDATE"
    assert decision.target_id == held.id


async def test_a_target_outside_the_list_is_repaired_rather_than_resolved() -> None:
    """Otherwise the index would be resolved against a list it does not index,
    and reconciliation would retire whichever row happened to be there."""
    held = memory("Beta Payroll charges 1,100 INR per seat.")
    reconciler = LLMReconciler(
        pipeline_for(
            [
                reply({"decision": "UPDATE", "target": 7, "reason": "the price moved recently"}),
                reply({"decision": "NOOP", "reason": "already known at this value"}),
            ]
        )
    )

    decision = await reconciler.decide("Beta charges 1,100 INR.", [(held, 0.02)])

    assert decision.decision == "NOOP"
    assert decision.target_id is None


async def test_an_add_that_names_a_target_is_repaired() -> None:
    held = memory("Beta Payroll charges 1,100 INR per seat.")
    reconciler = LLMReconciler(
        pipeline_for(
            [
                reply({"decision": "ADD", "target": 1, "reason": "they also hired a sales lead"}),
                reply({"decision": "ADD", "reason": "they also hired a sales lead"}),
            ]
        )
    )

    decision = await reconciler.decide("Beta hired a sales lead.", [(held, 0.2)])

    assert decision.decision == "ADD"
    assert decision.target_id is None


async def test_a_model_that_will_not_decide_degrades_to_add_not_noop() -> None:
    """The asymmetry is deliberate: a near-duplicate costs a row, while a wrong
    NOOP silently discards something the agent saw."""
    held = memory("Beta Payroll charges 1,100 INR per seat.")
    reconciler = LLMReconciler(
        pipeline_for([AIMessage(content="not json") for _ in range(4)]), max_repairs=2
    )

    decision = await reconciler.decide("Beta charges 900 INR.", [(held, 0.08)])

    assert decision.decision == "ADD"
    assert decision.target_id is None


async def test_no_neighbours_means_no_call_at_all() -> None:
    reconciler = LLMReconciler(pipeline_for([]))

    decision = await reconciler.decide("Beta charges 900 INR.", [])

    assert decision.decision == "ADD"


@pytest.mark.parametrize("decision", ["ADD", "NOOP"])
async def test_decisions_that_replace_nothing_resolve_to_no_target(decision: str) -> None:
    held = memory("Beta Payroll charges 1,100 INR per seat.")
    reconciler = LLMReconciler(
        pipeline_for([reply({"decision": decision, "reason": "nothing is being replaced here"})])
    )

    assert (await reconciler.decide("Beta charges 900 INR.", [(held, 0.08)])).target_id is None


@pytest.mark.parametrize("component", ["importance", "reconcile"])
@pytest.mark.parametrize("kind", ["budget", "recording", "provider"])
async def test_memory_decisions_preserve_control_errors_and_degrade_provider_failures(
    monkeypatch, component, kind
):
    from app.llm.errors import BudgetExhaustedError, CacheMissError, ProviderUnavailableError

    error = {
        "budget": BudgetExhaustedError("stop"),
        "recording": CacheMissError("missing"),
        "provider": ProviderUnavailableError("offline"),
    }[kind]

    async def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(
        f"app.agents.{'importance' if component == 'importance' else 'reconcile'}.run_structured",
        fail,
    )
    call: Any
    if component == "importance":
        call = BatchImportanceScorer(pipeline_for([])).score(
            "smb_buyer", ["Observed a price change."]
        )
    else:
        call = LLMReconciler(pipeline_for([])).decide(
            "Observed a price change.", [(memory("Old price."), 0.1)]
        )
    if kind == "provider":
        result = await call
        if component == "importance":
            assert len(result) == 1 and "heuristic" in result[0].reason
        else:
            assert result.decision == "ADD"
    else:
        with pytest.raises(type(error)) as caught:
            await call
        assert caught.value is error
