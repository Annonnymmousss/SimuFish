"""The tool contract: typed args, no raising, idempotent writes, a per-turn budget."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import uuid4

import pytest
from app.agents.tools import InMemoryToolCallLog, Tool, ToolBelt, ToolFailure
from app.domain.tools import ToolCallKey, ToolResult, hash_args
from app.llm.budget import call_context
from pydantic import BaseModel, Field


class EchoArgs(BaseModel):
    text: str = Field(min_length=1, max_length=50)
    times: int = Field(default=1, ge=1, le=3)


def echo_tool(*, mutates: bool = False, calls: list[str] | None = None) -> Tool[EchoArgs]:
    async def handler(args: EchoArgs) -> Mapping[str, Any]:
        if calls is not None:
            calls.append(args.text)
        return {"echoed": args.text * args.times}

    return Tool(
        name="echo",
        description="Repeat the given text. For testing only.",
        args=EchoArgs,
        handler=handler,
        mutates=mutates,
    )


def exploding_tool() -> Tool[EchoArgs]:
    async def handler(args: EchoArgs) -> Mapping[str, Any]:
        raise RuntimeError("the database is on fire")

    return Tool(name="boom", description="Always fails.", args=EchoArgs, handler=handler)


# --------------------------------------------------------------------- envelopes


async def test_a_successful_call_returns_its_data() -> None:
    belt = ToolBelt(tools=[echo_tool()])
    result = await belt.invoke("echo", {"text": "ab", "times": 2})

    assert result.ok is True
    assert result.as_payload() == {"ok": True, "echoed": "abab"}
    assert belt.calls_made == 1


async def test_bad_arguments_come_back_as_a_retryable_envelope() -> None:
    """The model can fix its own arguments, so this must reach it as information."""
    belt = ToolBelt(tools=[echo_tool()])
    result = await belt.invoke("echo", {"text": "", "times": 9})

    assert (result.ok, result.error_code, result.retryable) == (False, "invalid_arguments", True)
    assert result.message and "text" in result.message and "times" in result.message
    assert belt.calls_made == 0, "an invalid call should not spend the turn's budget"


async def test_an_unknown_tool_lists_what_is_available() -> None:
    belt = ToolBelt(tools=[echo_tool()])
    result = await belt.invoke("teleport")

    assert result.error_code == "unknown_tool"
    assert result.message and "echo" in result.message


async def test_a_handler_that_raises_never_escapes_into_the_loop() -> None:
    belt = ToolBelt(tools=[exploding_tool()])
    result = await belt.invoke("boom", {"text": "x"})

    assert (result.ok, result.error_code, result.retryable) == (False, "tool_error", True)
    assert result.message and "boom failed" in result.message
    # The exception type is logged, not handed to the model verbatim.
    assert "on fire" not in result.message


async def test_a_missing_optional_argument_uses_its_default() -> None:
    belt = ToolBelt(tools=[echo_tool()])
    assert (await belt.invoke("echo", {"text": "z"})).data == {"echoed": "z"}


# ----------------------------------------------------------------- the budget


async def test_the_turn_budget_stops_tool_use_without_failing_the_turn() -> None:
    belt = ToolBelt(tools=[echo_tool()], budget=2)

    assert (await belt.invoke("echo", {"text": "a"})).ok
    assert (await belt.invoke("echo", {"text": "b"})).ok
    assert belt.exhausted and belt.remaining == 0

    blocked = await belt.invoke("echo", {"text": "c"})
    assert blocked.error_code == "budget_exhausted"
    assert blocked.message and "Answer with what you already have" in blocked.message


# ------------------------------------------------------------- idempotent writes
#
# Exactly-once requires a real transaction, so those tests live in
# tests/integration/test_tools_scenarios.py: a mutating tool runs once across
# replays, a crash after the write leaves nothing behind, and a lost race rolls
# its own write back. What remains here is the read-only side.


async def test_read_only_tools_are_never_replayed() -> None:
    """The world changes between calls; a cached read would be a lie."""
    run, log = uuid4(), InMemoryToolCallLog()
    calls: list[str] = []

    for _ in range(2):
        with call_context(run_id=run, round=1, agent_id="a1"):
            belt = ToolBelt(tools=[echo_tool(mutates=False, calls=calls)], log=log)
            await belt.invoke("echo", {"text": "read"})

    assert calls == ["read", "read"]


async def test_the_audit_trail_keeps_no_payload_for_reads() -> None:
    run, log = uuid4(), InMemoryToolCallLog()

    with call_context(run_id=run, round=1, agent_id="a1"):
        await ToolBelt(tools=[echo_tool()], log=log).invoke("echo", {"text": "r"})

    recorded = log.entries[
        ToolCallKey(
            tool="echo",
            args_hash=hash_args({"text": "r", "times": 1}),
            run_id=run,
            round=1,
            agent_id="a1",
        )
    ]
    assert recorded.ok is True and recorded.data is None


async def test_calls_outside_a_run_are_not_logged() -> None:
    log = InMemoryToolCallLog()
    await ToolBelt(tools=[echo_tool()], log=log).invoke("echo", {"text": "adhoc"})
    assert log.entries == {}, "nothing to replay outside a run"


# ---------------------------------------------------------------- what the model sees


def test_tools_describe_themselves_for_the_model() -> None:
    belt = ToolBelt(tools=[echo_tool()])
    described = belt.describe()

    assert described[0]["name"] == "echo"
    assert "Repeat the given text" in described[0]["description"]
    assert set(described[0]["args"]["properties"]) == {"text", "times"}
    assert belt.names() == ["echo"]


def test_argument_fingerprints_ignore_key_order() -> None:
    assert hash_args({"a": 1, "b": 2}) == hash_args({"b": 2, "a": 1})
    assert hash_args({"a": 1}) != hash_args({"a": 2})


def test_a_key_without_a_run_is_not_replayable() -> None:
    assert ToolCallKey(tool="t", args_hash="h").replayable is False
    assert ToolCallKey(tool="t", args_hash="h", run_id=uuid4()).replayable is True


def test_the_failure_envelope_is_small_and_explicit() -> None:
    payload = ToolResult.failed("not_found", "no such scenario").as_payload()
    assert payload == {
        "ok": False,
        "error_code": "not_found",
        "retryable": False,
        "message": "no such scenario",
    }


async def test_a_named_failure_keeps_its_code_and_retryability() -> None:
    """A handler can describe an expected failure precisely instead of blowing up."""

    async def handler(args: EchoArgs) -> Mapping[str, Any]:
        raise ToolFailure("not_found", "no such thing; try searching", retryable=False)

    belt = ToolBelt(
        tools=[Tool(name="look", description="Look something up.", args=EchoArgs, handler=handler)]
    )
    result = await belt.invoke("look", {"text": "x"})

    assert (result.error_code, result.retryable) == ("not_found", False)
    assert result.message == "no such thing; try searching"


async def test_an_unexpected_exception_is_still_generic_and_retryable() -> None:
    """The distinction that matters: a bug or an outage is not a domain answer."""
    belt = ToolBelt(tools=[exploding_tool()])
    result = await belt.invoke("boom", {"text": "x"})
    assert (result.error_code, result.retryable) == ("tool_error", True)


def test_a_mutating_tool_without_a_database_is_refused() -> None:
    """Better to refuse than to offer a weaker guarantee than the name implies.

    Exactly-once needs the write and its record in one transaction, so a mutating
    tool with nowhere to run that transaction is a configuration error, not a
    runtime surprise.
    """
    with pytest.raises(ValueError, match="exactly-once"):
        ToolBelt(tools=[echo_tool(mutates=True)])


def test_read_only_tools_need_no_database() -> None:
    assert ToolBelt(tools=[echo_tool()]).names() == ["echo"]
