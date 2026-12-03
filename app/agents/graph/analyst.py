"""Independent bounded evidence loops, dispatched with Send and reduced in order."""

import json
import operator
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, run_structured
from app.domain.analyst import SECTIONS, AnalystBudget, AnalystDecision, AnalystQuery
from app.llm.budget import call_context
from app.llm.errors import CacheMissError, LLMError

type ReadTool = Callable[[AnalystQuery], Awaitable[dict[str, Any]]]


class AnalystState(TypedDict):
    run_id: str
    as_of_round: int
    sections: list[str]
    drafts: Annotated[list[dict[str, Any]], operator.add]
    assembled: list[dict[str, Any]]


class SectionState(TypedDict):
    run_id: str
    as_of_round: int
    section: str


def build_analyst_graph(
    caller: StructuredCaller,
    read: ReadTool,
    budget: AnalystBudget | None = None,
    *,
    structured: bool = False,
) -> Any:
    """No shared sessions or mutable counters between parallel section branches."""
    limits = budget or AnalystBudget()
    prompts = PromptRegistry()

    def dispatch(state: AnalystState) -> list[Send]:
        sections = state["sections"]
        if not sections or len(set(sections)) != len(sections) or set(sections) - set(SECTIONS):
            raise ValueError("choose unique, known Analyst sections")
        return [
            Send(
                "section",
                SectionState(
                    run_id=state["run_id"], as_of_round=state["as_of_round"], section=section
                ),
            )
            for section in sections
        ]

    async def section(state: SectionState) -> dict[str, Any]:
        history: list[dict[str, Any]] = []
        content: dict[str, Any] = {}
        generator_models: set[str] = set()
        draft, status = "", "budget_exhausted"

        def mode_check(value: AnalystDecision) -> list[str]:
            if structured and value.draft:
                return ["Return a structured section, not prose draft."]
            if not structured and value.section is not None:
                return ["Return a prose draft, not a structured section."]
            return []

        for step in range(limits.tool_calls + 1):
            remaining = limits.tool_calls - step
            try:
                with call_context(run_id=UUID(state["run_id"]), round=state["as_of_round"]):
                    result = await run_structured(
                        caller,
                        task="report",
                        prompt=prompts.render(
                            "analyst.report_section" if structured else "analyst.section",
                            section=state["section"],
                            as_of_round=state["as_of_round"],
                            remaining=remaining,
                            # The registry unescapes doubled template braces after
                            # substitution. Quote data braces so nested JSON and
                            # literal braces in untrusted evidence survive intact.
                            evidence=json.dumps(history, ensure_ascii=False)
                            .replace("{", "{{")
                            .replace("}", "}}"),
                        ),
                        output=AnalystDecision,
                        checks=(mode_check,),
                        # No repairs: a section has at most budget+1 model requests.
                        max_repairs=0,
                        max_output_tokens=limits.output_tokens,
                        temperature=0,
                        seed=0,
                        contract=(
                            '{"query": {"tool": "query_events", "limit": 20}} OR '
                            '{"section": {"claims": [{"text": "Observed change", '
                            '"citations": ["actual-event-id"], "confidence": 0.8, '
                            '"kind": "fact", "round": 1, "actor_id": "seller"}], '
                            '"abstention": ""}} OR '
                            '{"section": {"claims": [], "abstention": "Missing evidence"}}'
                            if structured
                            else '{"query": {"tool": "query_events", "limit": 20}, "draft": ""}'
                            ' OR {"query": null, "draft": "Evidence-based draft or abstention"}'
                        )
                        .replace("{", "{{")
                        .replace("}", "}}"),
                    )
            except CacheMissError:
                raise
            except LLMError as error:
                status = error.code
                break
            if result.response is not None and result.response.truncated:
                status = "truncated"
                break
            if result.response is not None:
                generator_models.add(result.response.model)
            if result.value.query is None:
                draft, status = result.value.draft, "draft"
                if result.value.section is not None:
                    content = result.value.section.model_dump(mode="json")
                break
            if not remaining:
                break
            query = result.value.query
            history.append({"query": query.model_dump(mode="json"), "result": await read(query)})
        return {
            "drafts": [
                {
                    "section": state["section"],
                    "text": draft or "Insufficient evidence to draft this section.",
                    "status": status,
                    "verified": False,
                    "tool_calls": len(history),
                    "evidence": history,
                    "generator_models": sorted(generator_models),
                    **(
                        {
                            "claims": content.get("claims", []),
                            "abstention": content.get(
                                "abstention", "Insufficient evidence to draft this section."
                            ),
                        }
                        if structured
                        else {}
                    ),
                }
            ]
        }

    def assemble(state: AnalystState) -> dict[str, Any]:
        by_section = {draft["section"]: draft for draft in state["drafts"]}
        return {"assembled": [by_section[name] for name in state["sections"]]}

    graph = StateGraph(AnalystState)
    graph.add_node("section", section)
    graph.add_node("assemble", assemble, defer=True)
    graph.add_conditional_edges(START, dispatch, ["section"])
    graph.add_edge("section", "assemble")
    graph.add_edge("assemble", END)
    return graph.compile()
