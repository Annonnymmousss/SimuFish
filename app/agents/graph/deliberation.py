"""Single-round Send fan-out; proposals fan in once, with no world mutations.

The Send payload contains only branch identity. Scoped dependencies construct
context inside that branch, and no sibling result is ever given to a turn.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal, TypedDict
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.core.logging import get_logger
from app.domain.actions import Wait
from app.domain.deliberation import AgentDeliberation
from app.llm.budget import call_context
from app.llm.errors import BudgetExhaustedError, CacheMissError

_log = get_logger("app.agents.graph.deliberation")


class BranchInput(TypedDict):
    run_id: str
    round_number: int
    agent_id: str


type DeliberateFn = Callable[[BranchInput], Awaitable[AgentDeliberation]]


def merge_results(
    current: dict[str, dict[str, Any]], incoming: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    result = {**current}
    for actor, value in incoming.items():
        if actor in result and result[actor] != value:
            raise ValueError("conflicting deliberation result for the same agent")
        result[actor] = value
    return result


class DeliberationState(TypedDict):
    run_id: str
    round_number: int
    active_agents: list[str]
    results: Annotated[dict[str, dict[str, Any]], merge_results]
    batch: list[dict[str, Any]]
    failed_turns: int
    budget_exhausted: bool


def initial_state(
    *, run_id: UUID, round_number: int, active_agents: list[str]
) -> DeliberationState:
    return DeliberationState(
        run_id=str(run_id),
        round_number=round_number,
        active_agents=list(active_agents),
        results={},
        batch=[],
        failed_turns=0,
        budget_exhausted=False,
    )


def dispatch(state: DeliberationState) -> list[Send] | Literal["collect"]:
    if not state["active_agents"]:
        return "collect"
    return [
        Send(
            "agent_turn",
            BranchInput(run_id=state["run_id"], round_number=state["round_number"], agent_id=actor),
        )
        for actor in state["active_agents"]
    ]


def build_deliberation_graph(
    turn: DeliberateFn, *, checkpointer: BaseCheckpointSaver[Any] | None = None
) -> Any:
    """No graph semaphore: all model calls use the shared pipeline/router admission."""

    async def prepare(state: DeliberationState) -> dict[str, Any]:
        UUID(state["run_id"])
        if state["round_number"] < 1:
            raise ValueError("deliberation round must be positive")
        active = state["active_agents"]
        if len(active) > 6 or len(set(active)) != len(active) or any(not a for a in active):
            raise ValueError("active agents must be unique with at most six members")
        return {}

    async def agent_turn(state: BranchInput) -> dict[str, Any]:
        with call_context(
            run_id=UUID(state["run_id"]), agent_id=state["agent_id"], round=state["round_number"]
        ):
            try:
                result = await turn(state.copy())
                if (result.agent_id, result.round_number) != (
                    state["agent_id"],
                    state["round_number"],
                ):
                    raise ValueError("turn returned another branch's result")
            except CacheMissError:
                raise  # Strict replay must expose missing recordings.
            except Exception as error:
                budget = isinstance(error, BudgetExhaustedError)
                code = "budget_exhausted" if budget else type(error).__name__[:100]
                result = AgentDeliberation(
                    agent_id=state["agent_id"],
                    round_number=state["round_number"],
                    proposal=Wait(reason=f"Deliberation unavailable ({code})."),
                    source="budget_exhausted" if budget else "branch_error",
                    error_code=code,
                )
            if result.failed:
                _log.warning(
                    "deliberation.branch_failed",
                    run_id=state["run_id"],
                    agent_id=state["agent_id"],
                    round=state["round_number"],
                    source=result.source,
                    error_code=result.error_code,
                )
        return {"results": {state["agent_id"]: result.model_dump(mode="json")}}

    async def collect(state: DeliberationState) -> dict[str, Any]:
        if set(state["results"]) != set(state["active_agents"]):
            raise ValueError("fan-in must contain exactly one result per active agent")
        turns = [
            AgentDeliberation.model_validate(state["results"][a]) for a in state["active_agents"]
        ]
        _log.info(
            "deliberation.collected",
            run_id=state["run_id"],
            round=state["round_number"],
            turns=len(turns),
            failed_turns=sum(t.failed for t in turns),
        )
        return {
            "batch": [t.model_dump(mode="json") for t in turns],
            "failed_turns": sum(t.failed for t in turns),
            "budget_exhausted": any(t.source == "budget_exhausted" for t in turns),
        }

    graph: StateGraph[DeliberationState, None, DeliberationState, DeliberationState] = StateGraph(
        DeliberationState
    )
    graph.add_node("prepare", prepare)
    graph.add_node("agent_turn", agent_turn)
    graph.add_node("collect", collect, defer=True)
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("prepare", dispatch, ["agent_turn", "collect"])
    graph.add_edge("agent_turn", "collect")
    graph.add_edge("collect", END)
    return graph.compile(checkpointer=checkpointer)
