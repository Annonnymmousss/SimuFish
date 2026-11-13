"""The simulation round: fan out one branch per agent, fan in once they are done.

```
START → plan_round ──Send──▶ agent_turn ─┐
            ▲                 agent_turn ─┼─▶ resolve_round ──(another round)──┐
            │                 agent_turn ─┘      (deferred)                    │
            └───────────────────────────────────────────────────────────────────┘
                                                        └──(halted)──▶ END
```

**What this subphase owns and what it does not.** The orchestration is the
deliverable: how many branches there are, what happens when they all write to the
same state at once, who waits for whom, who decides the round is over, and who
owns concurrency. What an agent *is* — a persona, its memory, its action set, the
referee that resolves what it tried — is Phases 7, 9 and 10. The turn is therefore
an injected function with a thin default, so the real one arrives without this
file changing.

Three decisions worth stating:

* **`Send` rather than one node per agent.** The number of agents is a property of
  the world, not of the code, so the branches cannot be drawn in advance. `Send`
  makes the fan-out a value computed from state — sixteen agents means sixteen
  branches, and a world with nine means nine.

* **The fan-in is deferred.** A plain fan-in node runs as soon as its own incoming
  edges are satisfied, which is the same thing as "when the shortest branch
  finishes" once branches differ in length — and they will, because an agent that
  reaches for a tool takes more steps than one that does not. `defer=True` makes it
  wait for the whole frontier. A test compares the two on an asymmetric graph
  rather than taking this on faith.

* **Concurrency is the router's business, not the graph's.** The graph is compiled
  without a concurrency cap, so all branches start at once and queue inside the
  `ModelRouter`'s per-model token buckets. Two queues in series would be worse
  than one: the graph would hold back calls the provider would have accepted,
  while still knowing nothing about RPM, TPM, daily quotas or which provider a
  task will actually fail over to.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from hashlib import sha256
from typing import Any, Literal, NotRequired, TypedDict
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import START, StateGraph
from langgraph.types import Send
from pydantic import BaseModel, Field

from app.agents.graph.state import EventRef, PendingAction, SimState, StateUpdate
from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import run_structured
from app.core.logging import get_logger
from app.domain.cost import CostRollup
from app.llm.budget import call_context
from app.memory.core import CoreMemoryReader
from app.memory.packing import pack
from app.memory.semantic import SemanticMemoryLifecycle

_log = get_logger("app.agents.graph.round")

#: Visibility of an event, as the feed and the retrieval filters see it.
Visibility = Literal["public", "private", "dm"]


class TurnInput(TypedDict):
    """What one branch of the fan-out receives.

    A `Send` carries its own payload rather than the whole state, which is the
    useful half of the API: a branch is handed the little it needs — who it is and
    when — instead of reading a shared blob and hoping nobody else wrote to it.
    """

    run_id: str
    round: int
    agent_id: str
    #: What this agent knows going in. Phase 7 replaces this with retrieved memory.
    situation: str
    core_memory: NotRequired[str]


#: What a turn does with that. Returns state updates, which the reducers merge.
type TurnFn = Callable[[TurnInput], Awaitable[StateUpdate]]


class AgentTurn(BaseModel):
    """The thin default turn's output. Phase 9's is much richer."""

    intent: str = Field(min_length=3, max_length=160)
    visibility: Visibility


def event_id(run_id: str, round_number: int, agent_id: str) -> str:
    """Derived, never generated.

    `append_unique` deduplicates the event channel by id, which only protects a
    replayed round if the id is a function of the round. A `uuid4()` here would
    turn every crash recovery into a second round's worth of history.
    """
    return sha256(f"{run_id}:{round_number}:{agent_id}".encode()).hexdigest()[:24]


def default_turn(pipeline: LLMPipeline, prompts: PromptRegistry | None = None) -> TurnFn:
    """One model call per agent per round, and one event to show for it.

    Deliberately shallow — no memory, no action set, no tools. It exists so the
    fan-out is exercised against a real provider path (and a real rate limiter)
    while the depth of a turn is still ahead of us.
    """
    registry = prompts or PromptRegistry()

    async def turn(state: TurnInput) -> StateUpdate:
        with call_context(
            run_id=UUID(state["run_id"]), round=state["round"], agent_id=state["agent_id"]
        ):
            result = await run_structured(
                pipeline,
                task="persona_turn",
                prompt=registry.render(
                    "sim.agent_turn",
                    agent_id=state["agent_id"],
                    round=state["round"],
                    situation="\n".join(
                        part for part in (state.get("core_memory", ""), state["situation"]) if part
                    )
                    or "(nothing yet)",
                ),
                output=AgentTurn,
                # An agent that cannot answer must not stop the round: the whole
                # point of a degraded fallback (2.2) is that one bad generation
                # costs one dull turn instead of the run.
                fallback=lambda: AgentTurn(intent="Waits and watches.", visibility="private"),
                max_output_tokens=600,
                prompts=registry,
            )
        action: PendingAction = {
            "agent_id": state["agent_id"],
            "round": state["round"],
            "name": "speak",
            "args": {"intent": result.value.intent},
            "cites": [],
        }
        event: EventRef = {
            "id": event_id(state["run_id"], state["round"], state["agent_id"]),
            "round": state["round"],
            "actor_id": state["agent_id"],
            "type": "action",
            "visibility": result.value.visibility,
        }
        # Only the channels this branch owns a slice of. `tokens_spent` is
        # pointedly absent: it is reconciled once per round by the fan-in.
        return {"events": [event], "pending_actions": [action]}

    return turn


# --------------------------------------------------------------------- the nodes


def build_nodes(
    pipeline: LLMPipeline,
    turn: TurnFn,
    semantic_memory: SemanticMemoryLifecycle | None = None,
    core_memory_reader: CoreMemoryReader | None = None,
) -> dict[str, Any]:
    async def plan_round(state: SimState) -> StateUpdate:
        """Open a round: which agents act, and which round it is.

        One writer, so `active_agents` can stay replace-on-write while everything
        the branches touch cannot.
        """
        config = state["config"]
        assert config is not None, "a run must be configured before it starts"
        carry = config.get("carry_memory", False)
        if carry and semantic_memory is None:
            raise ValueError("carry_memory requires a semantic memory lifecycle")
        if state["round"] == 0 and semantic_memory is not None:
            await semantic_memory.prepare_run(
                run_id=UUID(config["run_id"]),
                world_id=UUID(config["world_id"]),
                agents=config["agents"],
                carry_memory=carry,
            )
        active = list(config["agents"])
        round_number = state["round"] + 1
        _log.info(
            "sim.round_planned",
            run_id=config["run_id"],
            round=round_number,
            agents=len(active),
        )
        return {"round": round_number, "active_agents": active, "status": "running"}

    async def agent_turn(state: TurnInput) -> StateUpdate:
        if core_memory_reader is not None:
            core = await core_memory_reader.read_core_memory(
                run_id=UUID(state["run_id"]),
                agent_id=state["agent_id"],
            )
            if str(core.run_id) != state["run_id"] or core.agent_id != state["agent_id"]:
                raise ValueError("core memory belongs to another run or agent")
            if core.updated_round > state["round"]:
                raise ValueError("core memory cannot come from a future round")
            state = {**state, "core_memory": pack([], core=core).text}
        return await turn(state)

    async def resolve_round(state: SimState) -> StateUpdate:
        """Close the round, once every branch has finished.

        The fan-in is where anything cross-agent belongs: this is the only place
        in a round that can see all of it at once. Today that is the round's
        metrics and its token reconciliation; Phase 9 adds the referee that turns
        the actions agents *chose* into what actually happened.
        """
        config = state["config"]
        assert config is not None
        round_number = state["round"]
        this_round = [
            action for action in state["pending_actions"] if action["round"] == round_number
        ]
        halted = round_number >= config["max_rounds"]
        if halted and semantic_memory is not None:
            await semantic_memory.finish_run(
                run_id=UUID(config["run_id"]),
                world_id=UUID(config["world_id"]),
                agents=config["agents"],
                final_round=round_number,
            )
        # Distillation is part of this run's spend too.
        spent = await _billable(pipeline, config["run_id"])
        _log.info(
            "sim.round_resolved",
            run_id=config["run_id"],
            round=round_number,
            actions=len(this_round),
            events=len(state["events"]),
            tokens_spent=spent,
        )
        update: StateUpdate = {
            "metrics": {
                "actions": float(len(this_round)),
                "public_events": float(
                    sum(1 for event in state["events"] if event["visibility"] == "public")
                ),
            },
            "tokens_spent": spent,
        }
        if halted:
            return {**update, "status": "completed", "halt_reason": "max_rounds"}
        return update

    return {"plan_round": plan_round, "agent_turn": agent_turn, "resolve_round": resolve_round}


async def _billable(pipeline: LLMPipeline, run_id: str) -> int:
    """What this run has actually spent, from the ledger rather than from arithmetic."""
    entries = await pipeline.router.ledger.entries_for_run(UUID(run_id))
    return CostRollup.of(entries).billable_tokens


# --------------------------------------------------------------- the fan-out edge


def dispatch_turns(state: SimState) -> list[Send]:
    """One branch per active agent, decided at run time.

    Returning `Send`s from a conditional edge is what makes the width of the
    fan-out a property of the world rather than of this file.
    """
    config = state["config"]
    assert config is not None
    situation = _situation(state)
    return [
        Send(
            "agent_turn",
            TurnInput(
                run_id=config["run_id"],
                round=state["round"],
                agent_id=agent_id,
                situation=situation,
            ),
        )
        for agent_id in state["active_agents"]
    ]


def _situation(state: SimState) -> str:
    """A placeholder for retrieval: the public feed, newest last.

    Every agent currently sees the same thing, which is precisely what Phase 7
    fixes — memory is per-agent, and an agent acting on what it could not know is
    the failure mode that makes a simulation worthless.
    """
    public = [event for event in state["events"] if event["visibility"] == "public"]
    return "; ".join(f"round {event['round']}: {event['actor_id']} acted" for event in public[-12:])


def continue_or_halt(state: SimState) -> Literal["plan_round", "__end__"]:
    """`END` spelled out, because a conditional edge's return type has to be a Literal."""
    return "__end__" if state["status"] in ("completed", "halted", "failed") else "plan_round"


# --------------------------------------------------------------------- the graph


def build_round_graph(
    pipeline: LLMPipeline,
    *,
    turn: TurnFn | None = None,
    prompts: PromptRegistry | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    semantic_memory: SemanticMemoryLifecycle | None = None,
    core_memory_reader: CoreMemoryReader | None = None,
) -> Any:
    """Compile the round loop.

    No `max_concurrency`: see the module docstring. The rate limiter is the one
    queue, and it is the only one that knows what it is queueing for.
    """
    nodes = build_nodes(
        pipeline, turn or default_turn(pipeline, prompts), semantic_memory, core_memory_reader
    )
    graph: StateGraph[SimState, None, SimState, SimState] = StateGraph(SimState)

    graph.add_node("plan_round", nodes["plan_round"])
    graph.add_node("agent_turn", nodes["agent_turn"])
    # Deferred: wait for every branch, not for the first one to arrive.
    graph.add_node("resolve_round", nodes["resolve_round"], defer=True)

    graph.add_edge(START, "plan_round")
    graph.add_conditional_edges("plan_round", dispatch_turns, ["agent_turn"])
    graph.add_edge("agent_turn", "resolve_round")
    graph.add_conditional_edges("resolve_round", continue_or_halt)

    return graph.compile(checkpointer=checkpointer)


def agents_for(count: int) -> Sequence[str]:
    """Placeholder roster. Phase 9 generates these from the world's agent profiles."""
    return tuple(f"agent_{index}" for index in range(count))
