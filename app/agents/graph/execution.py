"""Checkpoint the expensive proposal before committing it; interrupt only at safe gates."""

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt


class ExecutionState(TypedDict, total=False):
    run_id: str
    next_stage: str
    schedule: dict[str, Any]
    batch: dict[str, Any]
    reason: str | None
    pause_reason: str | None


class Step(Protocol):
    async def __call__(self, state: ExecutionState) -> dict[str, Any]: ...


type Control = Callable[[ExecutionState, bool], Awaitable[str]]


def build_execution_graph(
    steps: dict[str, Step], control: Control, checkpointer: BaseCheckpointSaver[Any]
) -> Any:
    async def gate(state: ExecutionState) -> dict[str, Any]:
        decision = await control(state, False)
        while decision == "paused":
            interrupt(
                {
                    "run_id": state["run_id"],
                    "stage": state["next_stage"],
                    "reason": state.get("pause_reason"),
                }
            )
            decision = await control(state, True)
        if decision == "cancelled":
            return {"reason": "cancelled", "pause_reason": None}
        return {"pause_reason": None}

    def route(state: ExecutionState) -> str:
        return "finish" if state.get("reason") else state["next_stage"]

    graph = StateGraph(ExecutionState)
    for name, step in steps.items():
        graph.add_node(name, step)
    graph.add_node("gate", gate)
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "gate")
    graph.add_conditional_edges(
        "gate", route, {"plan": "plan", "deliver": "deliver", "finish": "finish"}
    )
    graph.add_edge("plan", "propose")
    graph.add_edge("propose", "resolve")
    graph.add_edge("resolve", "gate")
    graph.add_edge("deliver", "gate")
    graph.add_edge("finish", END)
    return graph.compile(checkpointer=checkpointer)
