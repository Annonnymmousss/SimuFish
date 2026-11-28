"""Visibility, temporal boundaries and compaction isolation are perception contracts."""

from __future__ import annotations

import asyncio
import hashlib
import json
from uuid import UUID

import pytest
from app.domain.events import Event
from app.domain.perception import PerceptionConfig, PerceptionSlice, plan_perception
from app.domain.referee import initial_state
from app.llm.base import ChatResponse, Usage
from app.llm.budget import current_context
from app.llm.errors import BudgetExhaustedError, CacheMissError, LLMError
from app.services.perception import PerceptionCompactionError, PerceptionService
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from tests.unit.test_referee import config as run_config

ROSTER = ("buyer_a", "buyer_b", "seller", "press")


def event(identifier="e0", *, round_number=0, actor="seller", visibility="public", recipients=()):
    return Event(
        id=identifier,
        round=round_number,
        actor_id=actor,
        visibility=visibility,
        recipients=recipients,
        summary=f"{identifier}: seller quoted 100 INR.",
        payload={"inspector_secret": "NEVER_SEND_PAYLOAD"},
    )


def plan(events, *, agent="buyer_a", round_number=3, last=None, cap=4):
    return plan_perception(
        events,
        agent_id=agent,
        roster=ROSTER,
        round_number=round_number,
        last_action_round=last,
        config=PerceptionConfig(max_items=cap),
    )


class Caller:
    def __init__(self, *, failure=None, malformed=False):
        self.requests = []
        self.contexts = []
        self.failure = failure
        self.malformed = malformed

    async def complete(self, task, request, *, priority=None):
        self.requests.append(request)
        self.contexts.append(current_context())
        await asyncio.sleep(0)
        if self.failure is not None:
            raise self.failure
        text = (
            "bad JSON"
            if self.malformed
            else json.dumps(
                {"summary": "I observed the seller quote 100 INR.", "kept": ["100 INR"]}
            )
        )
        return ChatResponse(text, "test", "test", Usage(10, 10), 1)


def snapshot(events):
    run = run_config()
    state = initial_state(run).model_copy(update={"round_number": 2, "events": tuple(events)})
    return run, state


def test_public_dm_actor_recipient_and_private_audiences():
    events = [
        event("public"),
        event("private", visibility="private"),
        event("dm", visibility="dm", recipients=("buyer_a",)),
        event("other-dm", visibility="dm", recipients=("buyer_b",)),
        event("own-private", actor="buyer_a", visibility="private"),
    ]
    visible = plan(events, cap=12)
    assert {e.id for e in visible.recent} == {"public", "dm", "own-private"}
    assert {e.id for e in plan(events, agent="seller", cap=12).recent} == {
        "public",
        "private",
        "dm",
        "other-dm",
    }
    assert {e.id for e in plan(events, agent="press", cap=12).recent} == {"public"}
    assert "NEVER_SEND_PAYLOAD" not in visible.model_dump_json()
    assert "recipients" not in visible.model_dump_json()


@given(
    visibility=st.lists(st.sampled_from(["public", "dm", "private"]), min_size=1, max_size=70),
    agent=st.sampled_from(ROSTER),
)
@settings(max_examples=100)
def test_every_recent_and_overflow_event_is_authorized(visibility, agent):
    events = [
        event(str(i), visibility=v, recipients=("buyer_a",) if v == "dm" else ())
        for i, v in enumerate(visibility)
    ]
    result = plan(events, agent=agent)
    expected = {
        e.id
        for e in events
        if e.visibility == "public"
        or e.actor_id == agent
        or (e.visibility == "dm" and agent in e.recipients)
    }
    all_ids = [e.id for e in (*result.overflow, *result.recent)]
    assert set(all_ids) == expected
    assert len(all_ids) == len(expected)
    assert len(result.recent) + bool(result.overflow) <= 4


def test_round_start_window_keeps_last_action_round_outcomes():
    events = [event(str(r), round_number=r) for r in range(5)]
    assert [e.id for e in plan(events, last=1).recent] == ["1", "2"]
    assert [e.id for e in plan(events, round_number=1).recent] == ["0"]
    assert [e.id for e in plan(events, last=2).recent] == ["2"]


def test_order_duplicates_and_cap_boundary_are_stable():
    events = [event(str(i), round_number=i // 2) for i in range(4)]
    assert plan(events) == plan([*reversed(events), events[0]])
    assert not plan(events).overflow
    result = plan([*events, event("extra", round_number=2)])
    assert len(result.recent) == 3
    assert len(result.overflow) == 2
    with pytest.raises(ValueError, match="conflicting"):
        plan([events[0], events[0].model_copy(update={"summary": "Changed record"})])


@pytest.mark.parametrize("last", [0, 3, 4, -1, True, 1.5])
def test_invalid_last_action_round_fails(last):
    with pytest.raises(ValueError, match="last action"):
        plan([], last=last)


@pytest.mark.parametrize("round_number", [0, -1, True, 1.5])
def test_invalid_current_round_fails(round_number):
    with pytest.raises(ValueError, match="positive integer"):
        plan([], round_number=round_number)


def test_unknown_agent_and_duplicate_roster_fail():
    with pytest.raises(ValueError, match="roster"):
        plan([], agent="outsider")
    with pytest.raises(ValueError, match="roster"):
        plan_perception(
            [],
            agent_id="a",
            roster=("a", "a"),
            round_number=1,
            last_action_round=None,
            config=PerceptionConfig(),
        )


@pytest.mark.parametrize("cap", [1, 65, True])
def test_invalid_caps_fail(cap):
    with pytest.raises(ValidationError):
        PerceptionConfig(max_items=cap)


async def test_small_and_empty_feeds_do_not_call_a_model():
    caller = Caller()
    service = PerceptionService(caller)
    for events in ([], [event()]):
        run, state = snapshot(events)
        result = await service.for_agent(run, state, agent_id="buyer_a")
        assert len(result.recent) == len(events)
        assert result.summary is None
        assert not caller.requests
        assert PerceptionSlice.model_validate_json(result.model_dump_json()) == result


async def test_all_overflow_reaches_bounded_compaction_after_filtering():
    events = [event(f"v{i:02}", round_number=i // 4) for i in range(10)]
    hidden = [
        event("HIDDEN_PRIVATE", visibility="private"),
        event("HIDDEN_DM", visibility="dm", recipients=("buyer_b",)),
    ]
    run, state = snapshot([*events, *hidden])
    caller = Caller()
    service = PerceptionService(
        caller, config=PerceptionConfig(max_items=4, compaction_batch_size=2)
    )
    before = state.model_dump_json()
    result = await service.for_agent(run, state, agent_id="buyer_a")
    assert result.summary is not None
    assert result.summary.event_count == 7
    assert [e.id for e in result.recent] == ["v07", "v08", "v09"]
    assert len(caller.requests) == 4
    sent_events: list[str] = []
    for request in caller.requests:
        messages = "\n".join(m.content for m in request.messages)
        assert "HIDDEN_" not in messages and "NEVER_SEND_PAYLOAD" not in messages
        lines = [json.loads(line) for line in messages.splitlines() if line.startswith('{"id":')]
        assert len(lines) <= 2
        sent_events.extend(item["id"] for item in lines)
        assert len(messages) < 7000
    assert sent_events == [f"v{i:02}" for i in range(7)]
    source = json.dumps(
        [e.model_dump(mode="json") for e in plan(events).overflow],
        sort_keys=True,
        separators=(",", ":"),
    )
    assert result.summary.source_digest == hashlib.sha256(source.encode()).hexdigest()
    assert result.summary.first_round == 0 and result.summary.last_round == 1
    assert state.model_dump_json() == before
    assert all(
        c.run_id == run.run_id and c.agent_id == "buyer_a" and c.round == 3 for c in caller.contexts
    )
    assert current_context().run_id is None
    rendered = result.render()
    assert "NEVER_SEND_PAYLOAD" not in rendered and "HIDDEN_" not in rendered
    assert "v00" not in rendered and "v09" in rendered
    assert len(rendered) < 4000


async def test_private_overflow_never_enters_another_agents_summary():
    events = [event(f"SECRET_{i}", actor="buyer_a", visibility="private") for i in range(10)]
    run, state = snapshot(events)
    caller = Caller()
    service = PerceptionService(caller, config=PerceptionConfig(max_items=2))
    own, other = await asyncio.gather(
        service.for_agent(run, state, agent_id="buyer_a"),
        service.for_agent(run, state, agent_id="buyer_b"),
    )
    assert own.summary is not None and len(own.recent) == 1
    assert not other.recent and other.summary is None
    assert "SECRET_" not in other.render()
    assert {c.agent_id for c in caller.contexts} == {"buyer_a"}


@pytest.mark.parametrize("failure", [LLMError("offline"), "malformed"])
async def test_compaction_failure_never_silently_returns_recent_tail(failure):
    run, state = snapshot([event(str(i)) for i in range(5)])
    caller = Caller(
        malformed=failure == "malformed", failure=None if failure == "malformed" else failure
    )
    service = PerceptionService(caller, config=PerceptionConfig(max_items=2))
    before = state.model_dump_json()
    with pytest.raises(PerceptionCompactionError):
        await service.for_agent(run, state, agent_id="buyer_a")
    assert state.model_dump_json() == before
    assert current_context().run_id is None


@pytest.mark.parametrize("error_type", [BudgetExhaustedError, CacheMissError])
async def test_budget_and_replay_errors_retain_their_identity(error_type):
    run, state = snapshot([event(str(i)) for i in range(5)])
    failure = error_type("stop")
    service = PerceptionService(Caller(failure=failure), config=PerceptionConfig(max_items=2))
    with pytest.raises(error_type) as raised:
        await service.for_agent(run, state, agent_id="buyer_a")
    assert raised.value is failure


async def test_wrong_run_unknown_agent_and_uncommitted_events_fail_before_model():
    run, state = snapshot([event()])
    caller = Caller()
    service = PerceptionService(caller)
    with pytest.raises(ValueError, match="another run"):
        await service.for_agent(
            run, state.model_copy(update={"run_id": UUID(int=123)}), agent_id="buyer_a"
        )
    with pytest.raises(ValueError, match="absent"):
        await service.for_agent(run, state, agent_id="outsider")
    with pytest.raises(ValueError, match="uncommitted"):
        await service.for_agent(
            run, state.model_copy(update={"events": (event(round_number=3),)}), agent_id="buyer_a"
        )
    assert not caller.requests


async def test_concurrent_private_compaction_keeps_each_prompt_scoped():
    events = [
        event(f"ONLY_{label}_{i}", actor=actor, visibility="private")
        for label, actor in (("A", "buyer_a"), ("B", "buyer_b"))
        for i in range(8)
    ]
    run, state = snapshot(events)
    caller = Caller()
    service = PerceptionService(
        caller, config=PerceptionConfig(max_items=2, compaction_batch_size=2)
    )
    a, b = await asyncio.gather(
        service.for_agent(run, state, agent_id="buyer_a"),
        service.for_agent(run, state, agent_id="buyer_b"),
    )
    assert a.summary is not None and b.summary is not None
    assert a.summary.source_digest != b.summary.source_digest
    for request, context in zip(caller.requests, caller.contexts, strict=True):
        text = "\n".join(m.content for m in request.messages)
        own, other = (
            ("ONLY_A_", "ONLY_B_") if context.agent_id == "buyer_a" else ("ONLY_B_", "ONLY_A_")
        )
        assert own in text and other not in text
    assert current_context().run_id is None


async def test_hidden_events_cannot_change_visible_summary_or_recent_slice():
    run, state = snapshot([event(str(i)) for i in range(8)])
    caller = Caller()
    service = PerceptionService(caller, config=PerceptionConfig(max_items=2))
    before = await service.for_agent(run, state, agent_id="buyer_a")
    hidden = event("UNRELATED_SECRET", actor="buyer_b", visibility="private")
    augmented = state.model_copy(update={"events": (*state.events, hidden)})
    after = await service.for_agent(run, augmented, agent_id="buyer_a")
    assert before == after
