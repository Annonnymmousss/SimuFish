"""Tools an agent may call, and the rules they all obey.

Four guarantees, so that an agent loop never has to defend itself:

  * **Typed arguments.** Pydantic validates before the handler runs; a bad
    argument comes back as an envelope the model can read and correct, not an
    exception.
  * **No raising.** Every failure — bad arguments, unknown tool, a dead
    database, a handler bug — becomes `ToolResult.failed(...)`.
  * **Exactly-once writes.** A mutating tool's write and its idempotency record
    commit in **one transaction**, so there is no window in which the write
    happened but was not recorded. Two concurrent duplicates race on a unique
    key; the loser's transaction — *including its write* — is rolled back and it
    returns the winner's result. This is what makes a LangGraph replay safe.

    The limit of this approach: it covers mutations in our own database, which
    is what every planned mutating tool does. A tool with an external side
    effect (an HTTP POST) cannot be made exactly-once this way and would need
    reserve-then-execute with a lease; `ToolBelt` refuses to register a mutating
    tool without a database rather than pretend otherwise.
  * **A per-turn budget.** An agent cannot spend a round calling tools in a
    loop: once the budget is gone, calls return `budget_exhausted` and the loop
    is expected to answer with what it has.

Descriptions and argument docstrings are written **for the model**: they are the
only documentation it ever sees.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.domain.tools import ToolCallKey, ToolResult, hash_args
from app.infra.db import Database
from app.llm.budget import current_context

_log = get_logger("app.agents.tools")

#: A read-only handler: validated arguments in, data out. It may raise; the belt
#: converts that into an envelope.
type Handler[A: BaseModel] = Callable[[A], Awaitable[Mapping[str, Any]]]
#: A mutating handler is handed the session its idempotency record is written in,
#: because exactly-once means the write and the record commit together.
type MutatingHandler[A: BaseModel] = Callable[[A, AsyncSession], Awaitable[Mapping[str, Any]]]


class ToolFailure(Exception):
    """Raised by a handler for an expected failure it wants to name.

    Lets a handler keep a plain happy path (`return data`) while still producing a
    precise envelope: `not_found` is information the model should act on, and is
    nothing like the `tool_error` an unexpected exception produces.
    """

    def __init__(self, error_code: str, message: str, *, retryable: bool = False) -> None:
        self.error_code = error_code
        self.message = message
        self.retryable = retryable
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class Tool[A: BaseModel]:
    name: str
    #: Written for the model, not for a developer: it decides from this alone.
    description: str
    args: type[A]
    #: `Handler` when `mutates` is false, `MutatingHandler` when it is true.
    handler: Handler[A] | MutatingHandler[A]
    #: Mutating tools are deduplicated per (run, round, agent, args), and run
    #: inside the transaction that records them.
    mutates: bool = False

    def schema(self) -> dict[str, Any]:
        return self.args.model_json_schema()


class ToolCallLog(Protocol):
    """Records tool calls, and replays mutating ones after a crash."""

    async def get(self, key: ToolCallKey) -> ToolResult | None: ...

    async def record(self, key: ToolCallKey, result: ToolResult, *, store_data: bool) -> None: ...

    async def record_in(self, session: AsyncSession, key: ToolCallKey, result: ToolResult) -> None:
        """Write the record in the caller's transaction, without committing.

        Must raise on a duplicate key rather than ignoring it: the conflict is how
        a concurrent duplicate learns to roll its own write back.
        """
        ...


class InMemoryToolCallLog:
    """Default log: used by tests and by calls made outside a run."""

    def __init__(self) -> None:
        self.entries: dict[ToolCallKey, ToolResult] = {}

    async def get(self, key: ToolCallKey) -> ToolResult | None:
        return self.entries.get(key)

    async def record(self, key: ToolCallKey, result: ToolResult, *, store_data: bool) -> None:
        self.entries[key] = result if store_data else ToolResult(ok=result.ok)

    async def record_in(self, session: AsyncSession, key: ToolCallKey, result: ToolResult) -> None:
        if key in self.entries:
            raise IntegrityError("duplicate tool call", (), Exception("duplicate"))
        self.entries[key] = result


@dataclass
class ToolBelt:
    """The tools available to one agent for one turn, with that turn's budget."""

    tools: Sequence[Tool[Any]]
    log: ToolCallLog = field(default_factory=InMemoryToolCallLog)
    #: Required if any tool mutates: its write and its record share a transaction.
    db: Database | None = None
    #: Calls allowed this turn. Exceeding it is not an error for the run — the
    #: turn simply ends with whatever the agent has.
    budget: int = 6
    calls_made: int = field(default=0, init=False)
    replays: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self._by_name = {tool.name: tool for tool in self.tools}
        if self.db is None and (mutating := [t.name for t in self.tools if t.mutates]):
            # Refusing beats offering a weaker guarantee than the name implies.
            raise ValueError(
                f"mutating tools need a database for exactly-once execution: {mutating}"
            )

    @property
    def exhausted(self) -> bool:
        return self.calls_made >= self.budget

    @property
    def remaining(self) -> int:
        return max(0, self.budget - self.calls_made)

    def names(self) -> list[str]:
        return sorted(self._by_name)

    def describe(self) -> list[dict[str, Any]]:
        """What the model is told about each tool."""
        return [
            {"name": tool.name, "description": tool.description, "args": tool.schema()}
            for tool in self.tools
        ]

    async def invoke(self, name: str, raw_args: Mapping[str, Any] | None = None) -> ToolResult:
        """Run a tool. Always returns an envelope."""
        raw_args = dict(raw_args or {})

        tool = self._by_name.get(name)
        if tool is None:
            return ToolResult.failed(
                "unknown_tool",
                f"No tool named {name!r}. Available: {', '.join(self.names())}.",
            )

        if self.exhausted:
            return ToolResult.failed(
                "budget_exhausted",
                f"You have used all {self.budget} tool calls for this turn. "
                "Answer with what you already have.",
            )

        try:
            args = tool.args.model_validate(raw_args)
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in item['loc']) or 'args'}: {item['msg']}"
                for item in error.errors(include_url=False, include_input=False)
            )
            # Retryable: the model can fix its own arguments.
            return ToolResult.failed("invalid_arguments", problems, retryable=True)

        key = self._key(tool, args)
        if tool.mutates and key.replayable and (recorded := await self.log.get(key)) is not None:
            return self._replay(tool, key, recorded)

        if tool.mutates and not key.replayable:
            # Exactly-once needs a run, round and agent to key on, which is
            # precisely what this module's docstring promises — so a mutating
            # tool called outside a turn is refused rather than run with a
            # weaker guarantee. Before this check it fell through to the
            # read-only path and crashed on arity, producing a `tool_error`
            # with a TypeError in it: the least informative possible answer to
            # a caller who simply forgot the context.
            return ToolResult.failed(
                "no_context",
                f"{tool.name} changes state and can only be called inside an "
                "agent's turn, which is what makes it exactly-once.",
            )

        if tool.mutates:
            return await self._execute_mutating(tool, args, key)

        self.calls_made += 1
        result = await self._execute(tool, args)
        if key.replayable:
            # Read-only calls keep an audit trail without a copy of the payload.
            await self.log.record(key, result, store_data=False)
        return result

    def _replay(self, tool: Tool[Any], key: ToolCallKey, recorded: ToolResult) -> ToolResult:
        self.replays += 1
        _log.info("tool.replayed", tool=tool.name, run_id=str(key.run_id), round=key.round)
        return recorded

    async def _execute_mutating(
        self, tool: Tool[Any], args: BaseModel, key: ToolCallKey
    ) -> ToolResult:
        """Run the write and record it in one transaction.

        Either both land or neither does, so there is no crash window. A duplicate
        running concurrently fails the unique key on commit, which rolls its write
        back; it then returns the winner's recorded result.
        """
        assert self.db is not None  # guaranteed by __post_init__
        self.calls_made += 1
        handler = cast(MutatingHandler[Any], tool.handler)
        try:
            async with self.db.session() as session:
                result = ToolResult.succeeded(**dict(await handler(args, session)))
                await self.log.record_in(session, key, result)
                await session.commit()
        except IntegrityError:
            # Lost the race. Our write was rolled back with the transaction.
            _log.info("tool.lost_race", tool=tool.name, run_id=str(key.run_id), round=key.round)
            winner = await self.log.get(key)
            if winner is not None:
                return self._replay(tool, key, winner)
            return ToolResult.failed(
                "conflict", f"{tool.name} is already running elsewhere.", retryable=True
            )
        except ToolFailure as failure:
            # Rolled back, and deliberately not recorded: nothing happened, so a
            # later attempt should be free to succeed.
            _log.info("tool.rejected", tool=tool.name, error_code=failure.error_code)
            return ToolResult.failed(
                failure.error_code, failure.message, retryable=failure.retryable
            )
        except Exception as error:
            _log.exception("tool.failed", tool=tool.name, error_type=type(error).__name__)
            return ToolResult.failed(
                "tool_error", f"{tool.name} failed: {type(error).__name__}.", retryable=True
            )
        return result

    async def _execute(self, tool: Tool[Any], args: BaseModel) -> ToolResult:
        handler = cast(Handler[Any], tool.handler)
        try:
            return ToolResult.succeeded(**dict(await handler(args)))
        except ToolFailure as failure:
            _log.info("tool.rejected", tool=tool.name, error_code=failure.error_code)
            return ToolResult.failed(
                failure.error_code, failure.message, retryable=failure.retryable
            )
        except Exception as error:
            _log.exception("tool.failed", tool=tool.name, error_type=type(error).__name__)
            return ToolResult.failed(
                "tool_error", f"{tool.name} failed: {type(error).__name__}.", retryable=True
            )

    @staticmethod
    def _key(tool: Tool[Any], args: BaseModel) -> ToolCallKey:
        context = current_context()
        return ToolCallKey(
            tool=tool.name,
            args_hash=hash_args(args.model_dump(mode="json")),
            run_id=context.run_id,
            round=context.round,
            agent_id=context.agent_id,
        )
