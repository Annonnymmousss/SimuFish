"""Read-only, run-scoped Analyst tools over a pinned observed trace."""

import json
from typing import Any
from uuid import UUID

from app.agents.graph.analyst import AnalystState, build_analyst_graph
from app.agents.structured import StructuredCaller
from app.core.errors import ConflictError
from app.domain.analyst import SECTIONS, AnalystBudget, AnalystQuery
from app.domain.divergence import DivergenceReport
from app.domain.halting import ExecutionReport, metric_vector
from app.domain.memory import MemoryScope
from app.domain.reports import AnalystReport, EventReference, ReportSection
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.services.divergence import DivergenceService
from app.services.repeats import RepeatService
from app.services.runs import RunService

MAX_RESULT_CHARS = 16_000


class AnalystTools:
    """Privileged run Analyst; never reuse this for per-agent interrogation.

    The caller selects the run/horizon and comparison, never the model. Round
    receipts are copied once. Each memory call owns a separate database session.
    """

    def __init__(
        self,
        db: Database,
        report: ExecutionReport,
        *,
        as_of_round: int | None = None,
        divergence: DivergenceReport | None = None,
    ) -> None:
        self.db = db
        self.report = ExecutionReport.model_validate_json(report.model_dump_json())
        horizon = report.final_state.round_number
        self.as_of_round = horizon if as_of_round is None else as_of_round
        if not 0 <= self.as_of_round <= horizon:
            raise ValueError("Analyst horizon must be within observed rounds")
        self.run_id = report.run.run_id
        self.agents = frozenset(report.run.world.agent_ids)
        self.divergence = divergence

    def _page(
        self, query: AnalystQuery, rows: list[dict[str, Any]], *, paginated: bool = False
    ) -> dict[str, Any]:
        candidates = rows if paginated else rows[query.offset : query.offset + query.limit + 1]
        selected: list[dict[str, Any]] = []
        size = 0
        for row in candidates[: query.limit]:
            length = len(json.dumps(row, ensure_ascii=False))
            if size + length > MAX_RESULT_CHARS:
                break
            selected.append(row)
            size += length
        more = len(candidates) > len(selected)
        return {
            "run_id": str(self.run_id),
            "as_of_round": self.as_of_round,
            "items": selected,
            "next_offset": query.offset + len(selected) if more and selected else None,
            "truncated": more,
            "error": "row_exceeds_result_budget" if more and not selected else None,
        }

    async def read(self, query: AnalystQuery) -> dict[str, Any]:
        if query.agent is not None and query.agent not in self.agents:
            return {"error": "unknown_agent"}
        upper = self.as_of_round if query.round_to is None else query.round_to
        if upper > self.as_of_round or query.round_from > self.as_of_round:
            return {"error": "round_outside_observed_horizon"}
        trace = [
            receipt.snapshot
            for receipt in self.report.trace
            if query.round_from <= receipt.snapshot.result.round_number <= upper
        ]
        rows: list[dict[str, Any]] = []
        if query.tool == "query_events":
            rows = [
                event.model_dump(mode="json")
                for snapshot in trace
                for event in snapshot.result.events
                if (query.agent is None or event.actor_id == query.agent)
                and (query.visibility is None or event.visibility == query.visibility)
                and query.text.casefold() in event.summary.casefold()
            ]
        elif query.tool == "get_agent_actions":
            rows = [
                {
                    "round": snapshot.result.round_number,
                    "agent_id": action.agent_id,
                    "action": action.action.model_dump(mode="json"),
                    "accepted": action.accepted,
                    "event_id": action.event.id,
                }
                for snapshot in trace
                for action in snapshot.result.resolutions
                if action.agent_id == query.agent
                and (query.accepted is None or query.accepted == action.accepted)
            ]
        elif query.tool == "get_metric_series":
            rows = [
                {"round": snapshot.result.round_number, "metric": query.metric, "value": str(value)}
                for snapshot in trace
                if (value := metric_vector(snapshot).get(query.metric or "")) is not None
            ]
            if not rows:
                return {"error": "metric_not_observed", "metric": query.metric}
        elif query.tool == "search_memories":
            assert query.agent is not None  # required by AnalystQuery
            async with self.db.session() as session:
                memories = await MemoryRepository(
                    session, MemoryScope(run_id=self.run_id, agent_id=query.agent)
                ).search_text(
                    query.text,
                    as_of_round=upper,
                    from_round=query.round_from,
                    offset=query.offset,
                    limit=query.limit + 1,
                )
            # Return beliefs valid at upper and written within the requested window.
            rows = [memory.model_dump(mode="json") for memory in memories]
            return self._page(query, rows, paginated=True)
        else:
            if self.divergence is None:
                return {"error": "comparison_not_configured"}
            # Calibrated detection examines whole cohorts. Do not reveal a future
            # comparison when the Analyst is restricted to a historical horizon.
            if self.as_of_round != self.report.final_state.round_number:
                return {"error": "comparison_unavailable_at_historical_horizon"}
            if query.round_from != 0 or query.round_to is not None:
                return {"error": "comparison_requires_full_observed_horizon"}
            summary = self.divergence.model_dump(mode="json", exclude={"evidence", "detection"})
            summary["detection"] = self.divergence.detection.model_dump(
                mode="json", exclude={"rounds"}
            )
            rows = [{"kind": "comparison", **summary}]
            rows.extend(
                {
                    "kind": "evidence",
                    "condition": evidence.condition,
                    "run_id": str(evidence.run_id),
                    "seed": evidence.seed,
                    "round": evidence.round_number,
                    "event": event.model_dump(mode="json"),
                }
                for evidence in self.divergence.evidence
                for event in evidence.events
            )
        return self._page(query, rows)


class AnalystService:
    def __init__(self, runs: RunService, caller: StructuredCaller | None = None) -> None:
        self.runs = runs
        self.caller = caller or runs.pipeline

    async def draft(
        self,
        run_id: UUID,
        *,
        as_of_round: int | None = None,
        sections: tuple[str, ...] = SECTIONS,
        budget: AnalystBudget | None = None,
        comparison: tuple[UUID, UUID] | None = None,
        structured: bool = False,
    ) -> dict[str, Any]:
        report = await self.runs.report(run_id)
        divergence = None
        if comparison is not None:
            group = await RepeatService(self.runs).get(comparison[0])
            member_runs = {member.run_id for member in group.members}
            if group.paired_with is not None:
                control = await RepeatService(self.runs).get(group.paired_with)
                member_runs.update(member.run_id for member in control.members)
            if run_id not in member_runs:
                raise ConflictError("Comparison does not include the Analyst run.")
            divergence = await DivergenceService(self.runs).report(*comparison)
        tools = AnalystTools(self.runs.db, report, as_of_round=as_of_round, divergence=divergence)
        graph = build_analyst_graph(self.caller, tools.read, budget, structured=structured)
        result = await graph.ainvoke(
            AnalystState(
                run_id=str(run_id),
                as_of_round=tools.as_of_round,
                sections=list(sections),
                drafts=[],
                assembled=[],
            ),
            config={"max_concurrency": 3},
        )
        return {
            "run_id": str(run_id),
            "as_of_round": tools.as_of_round,
            "verified": False,
            "sections": result["assembled"],
        }

    async def report(
        self,
        run_id: UUID,
        *,
        as_of_round: int | None = None,
        budget: AnalystBudget | None = None,
        comparison: tuple[UUID, UUID] | None = None,
    ) -> AnalystReport:
        """Six typed sections; link provenance comes from tools, not model URLs.

        Unknown citations remain visible and unresolved until verification in
        12.3. No existence or support verdict is inferred from schema validity.
        """
        raw = await self.draft(
            run_id,
            as_of_round=as_of_round,
            budget=budget,
            comparison=comparison,
            structured=True,
        )
        sections = tuple(
            ReportSection.model_validate(
                {
                    key: value
                    for key, value in section.items()
                    if key in {"claims", "abstention", "status", "tool_calls", "generator_models"}
                }
                | {"name": section["section"]}
            )
            for section in raw["sections"]
        )
        cited = {
            event_id
            for section in sections
            for claim in section.claims
            for event_id in claim.citations
        }
        sources: dict[tuple[UUID, str], EventReference] = {}
        for section in raw["sections"]:
            for entry in section["evidence"]:
                result, tool = entry["result"], entry["query"]["tool"]
                for item in result.get("items", []):
                    source_run = result.get("run_id")
                    event_id = None
                    if tool == "query_events":
                        event_id = item.get("id")
                    elif tool == "get_agent_actions":
                        event_id = item.get("event_id")
                    elif tool == "get_divergence" and item.get("kind") == "evidence":
                        source_run = item.get("run_id")
                        event_id = item["event"].get("id")
                    if source_run is not None and event_id in cited:
                        ref = EventReference(run_id=UUID(source_run), event_id=event_id)
                        sources[(ref.run_id, ref.event_id)] = ref
        return AnalystReport(
            run_ids=tuple(dict.fromkeys([run_id, *(ref.run_id for ref in sources.values())])),
            as_of_round=raw["as_of_round"],
            sections=sections,
            citation_sources=tuple(sources.values()),
        )
