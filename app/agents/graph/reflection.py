"""The reflection loop as a graph: ask, recall, synthesise, write back.

```
START → ask ──▶ recall ──▶ synthesise ──▶ write ──▶ END
         │        │            │            │
   2-3 questions  │     insights, each   kind=reflection
   from recent    │     citing the       + derived_from
   memories       │     memories it      links to every
                  │     rests on        source
          retrieval per question,
          one agent's namespace only
```

**Three nodes rather than one, because the steps fail differently.** Asking can
produce questions the memories cannot answer; retrieval can come back empty;
synthesis can invent a specific. Separate nodes mean a checkpoint between each,
so a crashed reflection resumes at the step it failed on rather than paying for
the whole loop again — and the graph is where Phase 3's durability already lives.

**Retrieval is a loop inside one node, not a fan-out.** Two or three questions
with no model call each is not worth sixteen branches' worth of reducer
machinery; `Send` is for when the width is a property of the world, which here it
is not.

**The write is the part with the invariant.** A reflection that loses its sources
is an assertion, and Phase 12's report cites findings that cite reflections that
have to cite events. So `derived_from` links are written for every source, in the
same transaction as the reflection itself, and an insight whose citations cannot
be resolved is dropped rather than stored uncited — the same rule Phase 4 applied
to extraction, for the same reason.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Annotated, Any, TypedDict
from uuid import UUID, uuid4

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import run_structured
from app.core.logging import get_logger
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.memory.packing import TAG_LENGTH, render, tag_for
from app.memory.reflection import (
    DEPTH_KEY,
    MAX_DEPTH,
    citable_sources,
    depth_for,
    depth_of,
    eligible_sources,
)

_log = get_logger("app.agents.graph.reflection")

#: How many recent memories the question step reads. Enough for a pattern to be
#: visible, few enough to stay inside a prompt budget alongside the instructions.
QUESTION_WINDOW = 20
#: How many memories each question retrieves. Small, because synthesis has to fit
#: them all in one prompt and an insight resting on twelve memories is usually
#: resting on three.
RECALL_PER_QUESTION = 6
MIN_QUESTIONS = 2
MAX_QUESTIONS = 3


class Questions(BaseModel):
    """What the agent decides to ask itself."""

    questions: list[str] = Field(min_length=MIN_QUESTIONS, max_length=MAX_QUESTIONS)


class Insight(BaseModel):
    """One conclusion, and the memories it rests on."""

    text: str = Field(min_length=10, max_length=300)
    #: Tags as shown in the prompt, without the `[m:` wrapper.
    cites: list[str] = Field(min_length=1)
    importance: int = Field(ge=1, le=10)


class Insights(BaseModel):
    insights: list[Insight] = Field(min_length=1, max_length=3)


def _cites_are_resolvable(tags: frozenset[str]) -> object:
    """Gate 2: an insight citing a tag that was never shown cannot be defended.

    The same rule as Phase 4's extraction provenance — the model quotes, the code
    locates the quote — and the same reason: an uncitable claim is worse than a
    missing one, because a report will cite it and the citation will point
    nowhere.
    """

    def check(value: Insights) -> list[str]:
        problems = []
        for index, insight in enumerate(value.insights):
            unknown = [tag for tag in insight.cites if tag not in tags]
            if unknown:
                problems.append(
                    f"insight {index + 1} cites {', '.join(unknown)}, which was not in the "
                    "memories given; cite only the tags listed"
                )
        return problems

    return check


def _append_notes(current: list[str] | None, incoming: list[str] | None) -> list[str]:
    return [*(current or []), *(incoming or [])]


class ReflectionState(TypedDict):
    """What the loop carries between steps.

    Plain dicts and strings, like every other graph here: LangGraph refuses
    unregistered types from a checkpoint, and a serializer allowlist would have
    to be threaded through every checkpointer.
    """

    run_id: str
    agent_id: str
    archetype: str
    round: int
    #: Recent memories, as `{"tag", "id", "line", "depth"}`.
    recent: list[dict[str, Any]]
    questions: Annotated[list[str], lambda current, incoming: list(incoming or current or [])]
    #: Retrieved per question: `{"question", "memories": [...]}`.
    recalled: list[dict[str, Any]]
    #: Written reflections, as `{"id", "text", "importance", "sources": [...]}`.
    written: list[dict[str, Any]]
    depth: int
    #: Why a step did nothing, appended rather than replaced: `ask` and `write`
    #: both have something to say about an empty reflection, and a
    #: replace-on-write channel would keep only whichever ran last.
    notes: Annotated[list[str], _append_notes]


#: What a reflection needs of the store. A protocol-shaped callable rather than a
#: repository, so the graph can be driven in a test without a database and the
#: service decides what one agent's namespace means.
type RecallFn = Callable[[str, int], Awaitable[list[Memory]]]
type WriteFn = Callable[[Sequence[Memory], dict[UUID, list[UUID]]], Awaitable[list[Memory]]]


def build_nodes(
    pipeline: LLMPipeline,
    *,
    recall: RecallFn,
    write: WriteFn,
    prompts: PromptRegistry | None = None,
) -> dict[str, Any]:
    registry = prompts or PromptRegistry()

    async def ask(state: ReflectionState) -> dict[str, Any]:
        """Two or three questions the agent would usefully ask itself."""
        if not state["recent"]:
            return {"questions": [], "notes": ["nothing recent enough to reflect on"]}
        result = await run_structured(
            pipeline,
            task="reflection",
            prompt=registry.render(
                "memory.reflect_questions",
                archetype=state["archetype"],
                round=state["round"],
                memories="\n".join(item["line"] for item in state["recent"]),
            ),
            output=Questions,
            # A reflection that cannot think of a question is a no-op, not a
            # failure: better than two invented questions about memories the
            # agent does not hold.
            fallback=lambda: Questions(
                questions=[
                    "What has changed for me in the last few rounds?",
                    "Which of the actors around me is behaving differently?",
                ]
            ),
            temperature=0.0,
            max_output_tokens=600,
            prompts=registry,
        )
        _log.info(
            "reflection.asked",
            agent_id=state["agent_id"],
            round=state["round"],
            questions=len(result.value.questions),
            source=result.source,
        )
        return {"questions": result.value.questions}

    async def recall_node(state: ReflectionState) -> dict[str, Any]:
        """Retrieve for each question, in this agent's namespace and as of now."""
        recalled: list[dict[str, Any]] = []
        for question in state["questions"]:
            memories = eligible_sources(await recall(question, state["round"]))
            taken: set[str] = set()
            recalled.append(
                {
                    "question": question,
                    "memories": [
                        {
                            "tag": (tag := tag_for(memory, taken)),
                            "id": str(memory.id),
                            "line": render(memory, tag),
                        }
                        for memory in memories[:RECALL_PER_QUESTION]
                    ],
                }
            )
        _log.info(
            "reflection.recalled",
            agent_id=state["agent_id"],
            questions=len(recalled),
            memories=sum(len(entry["memories"]) for entry in recalled),
        )
        return {"recalled": recalled}

    async def synthesise(state: ReflectionState) -> dict[str, Any]:
        """One to three insights per question, each citing what it rests on."""
        written: list[dict[str, Any]] = []
        for entry in state["recalled"]:
            memories = entry["memories"]
            if not memories:
                continue
            tags = frozenset(item["tag"] for item in memories)
            result = await run_structured(
                pipeline,
                task="reflection",
                prompt=registry.render(
                    "memory.reflect_synthesize",
                    archetype=state["archetype"],
                    question=entry["question"],
                    memories="\n".join(item["line"] for item in memories),
                ),
                output=Insights,
                checks=[_cites_are_resolvable(tags)],  # type: ignore[list-item]
                # No fallback: an insight is only worth storing if it cites
                # something real, and a degraded one would be an uncitable
                # memory that later rounds retrieve and reason from.
                temperature=0.0,
                max_output_tokens=800,
                prompts=registry,
            )
            by_tag = {item["tag"]: item["id"] for item in memories}
            for insight in result.value.insights:
                sources = [by_tag[tag] for tag in insight.cites if tag in by_tag]
                if not sources:
                    continue
                written.append(
                    {
                        "question": entry["question"],
                        "text": insight.text,
                        "importance": insight.importance,
                        "sources": sources,
                    }
                )
        _log.info(
            "reflection.synthesised",
            agent_id=state["agent_id"],
            insights=len(written),
            questions=len(state["recalled"]),
        )
        return {"written": written}

    async def write_node(state: ReflectionState) -> dict[str, Any]:
        """Store the reflections and the links back to every source."""
        if not state["written"]:
            return {"notes": ["no insights to write"]}
        scope = MemoryScope(run_id=UUID(state["run_id"]), agent_id=state["agent_id"])
        depth_by_id = {item["id"]: int(item.get("depth", 0)) for item in state["recent"]}
        memories: list[Memory] = []
        links: dict[UUID, list[UUID]] = {}

        for item in state["written"]:
            source_ids = [UUID(value) for value in item["sources"]]
            # Depth from the sources actually cited, not from the window: a
            # reflection over observations is first-order even in a round where
            # second-order reflections exist.
            depth = 1 + max((depth_by_id.get(value, 0) for value in item["sources"]), default=0)
            if depth > MAX_DEPTH:
                continue
            identifier = uuid4()
            memories.append(
                Memory(
                    id=identifier,
                    run_id=scope.run_id,
                    agent_id=scope.agent_id,
                    kind="reflection",
                    text=item["text"],
                    importance=item["importance"],
                    round=state["round"],
                    # Reflections cite memories, not events, so the event ids are
                    # inherited through the links rather than copied here — the
                    # chain is the record.
                    provenance={
                        "question": item["question"],
                        DEPTH_KEY: depth,
                        "source_memory_ids": item["sources"],
                    },
                    valid_from=state["round"],
                    dedupe_key=dedupe_key(scope.agent_id, tuple(item["sources"]), item["text"]),
                )
            )
            links[identifier] = source_ids

        stored = await write(memories, links)
        _log.info(
            "reflection.written",
            agent_id=state["agent_id"],
            round=state["round"],
            written=len(stored),
            skipped_duplicate=len(memories) - len(stored),
        )
        return {
            "written": [
                {**item, "id": str(memory.id)}
                for item, memory in zip(state["written"][: len(stored)], stored, strict=False)
            ],
            "depth": max((depth_for([memory]) - 1 for memory in stored), default=0),
        }

    return {
        "ask": ask,
        "recall": recall_node,
        "synthesise": synthesise,
        "write": write_node,
    }


def build_reflection_graph(
    pipeline: LLMPipeline,
    *,
    recall: RecallFn,
    write: WriteFn,
    prompts: PromptRegistry | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> Any:
    """Compile the loop. Linear: each step needs the whole of the previous one."""
    nodes = build_nodes(pipeline, recall=recall, write=write, prompts=prompts)
    graph: StateGraph[ReflectionState, None, ReflectionState, ReflectionState] = StateGraph(
        ReflectionState
    )
    for name in ("ask", "recall", "synthesise", "write"):
        graph.add_node(name, nodes[name])
    graph.add_edge(START, "ask")
    graph.add_edge("ask", "recall")
    graph.add_edge("recall", "synthesise")
    graph.add_edge("synthesise", "write")
    graph.add_edge("write", END)
    return graph.compile(checkpointer=checkpointer)


def recent_for(memories: Sequence[Memory], *, limit: int = QUESTION_WINDOW) -> list[dict[str, Any]]:
    """The question step's input: recent memories, tagged and rendered.

    Tags are assigned once here and reused by the recall step, so an insight's
    citation resolves against the same mapping the model was shown. Generating
    them twice is how a citation silently points at the wrong memory.
    """
    taken: set[str] = set()
    items = []
    for memory in list(memories)[:limit]:
        tag = tag_for(memory, taken)
        items.append(
            {
                "tag": tag,
                "id": str(memory.id),
                "line": render(memory, tag),
                # `provenance` is `dict[str, object]`, so the depth goes through
                # the one function that knows how to read it rather than an
                # inline cast that would drift from it.
                "depth": depth_of(memory),
            }
        )
    return items


def initial_state(
    *,
    run_id: UUID,
    scope_agent: str,
    archetype: str,
    round_number: int,
    recent: Sequence[Memory],
) -> ReflectionState:
    return ReflectionState(
        run_id=str(run_id),
        agent_id=scope_agent,
        archetype=archetype,
        round=round_number,
        recent=recent_for(recent),
        questions=[],
        recalled=[],
        written=[],
        depth=0,
        notes=[],
    )


__all__ = [
    "MAX_QUESTIONS",
    "MIN_QUESTIONS",
    "TAG_LENGTH",
    "Insight",
    "Insights",
    "Questions",
    "ReflectionState",
    "build_nodes",
    "build_reflection_graph",
    "citable_sources",
    "initial_state",
    "recent_for",
]
