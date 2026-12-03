"""Replayable production-graph/chat evaluation; reference labels never enter prompts."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid5

from app.agents.critic import critique
from app.agents.graph.analyst import build_analyst_graph
from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import extract_json
from app.core.config import Settings
from app.domain.analyst import AnalystBudget, AnalystQuery
from app.domain.events import Event
from app.domain.interrogation import AgentAnswer, AgentQuestion
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.domain.reports import CitationEvidence, ReportClaim
from app.domain.verification import citation_errors
from app.infra.models import MemoryRow
from app.infra.repositories.memories import MemoryRepository
from app.llm.base import ChatRequest, ChatResponse
from app.llm.cache import FileCacheStore, ResponseCache, cache_key
from app.llm.pool import ProviderPool
from app.llm.registry import ModelRegistry, ModelSpec, Task
from app.llm.router import ModelRouter
from app.services.interrogation import InterrogationService
from app.services.runs import RunService
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete

ROOT = Path(__file__).parent
CASES = ROOT / "cases" / "grounding.json"
RECORDINGS = ROOT / "fixtures" / "grounding"
REVIEWS = ROOT / "labels" / "grounding-review.json"
EVAL_MODEL = "gemini-3.5-flash-lite"
NAMESPACE = UUID("eb591435-c2e7-4e67-9bd1-39cda0cf03ab")


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatCase(Closed):
    id: str
    agent_id: str
    question: str
    answerable: bool
    expected_terms: tuple[str, ...] = ()
    forbidden_terms: tuple[str, ...] = ()


class Suite(Closed):
    version: Literal[1]
    events: tuple[Event, ...]
    chats: tuple[ChatCase, ...]


def load_suite() -> Suite:
    suite = Suite.model_validate_json(CASES.read_text())
    if len(suite.events) != 20 or len({e.id for e in suite.events}) != 20:
        raise ValueError("the report sample must contain twenty distinct evidence cases")
    if len(suite.chats) != 15 or sum(not c.answerable for c in suite.chats) != 5:
        raise ValueError("the chat sample must contain ten answerable and five unanswerable probes")
    if len({c.id for c in suite.chats}) != 15:
        raise ValueError("duplicate chat probes")
    if any(c.answerable and not c.expected_terms for c in suite.chats):
        raise ValueError("answerable cases require reference terms")
    return suite


class GroundingRegistry(ModelRegistry):
    def get(self, name: str) -> ModelSpec:
        spec = super().get(name)
        # Conservative recording admission; cache hits do not spend this allowance.
        return replace(spec, rpm=5) if name == EVAL_MODEL else spec

    def for_task(self, task: Task) -> ModelSpec:
        return self.get(EVAL_MODEL) if task == "report" else super().for_task(task)


def evaluation_pipeline(mode: Literal["replay_only", "cache_first"]) -> LLMPipeline:
    settings = Settings(
        llm_mode=mode,
        llm_failover=False,
        llm_provider_override=None,
        llm_max_attempts=1,
        llm_request_timeout_s=45,
    )
    if mode == "replay_only":
        settings = settings.model_copy(update={"google_api_key": None, "groq_api_key": None})
    pool = ProviderPool(settings, registry=GroundingRegistry())
    router = ModelRouter(settings, pool)
    router._cache = ResponseCache(mode, FileCacheStore(RECORDINGS))
    return LLMPipeline(router)


class ObservedCaller:
    def __init__(self, pipeline: LLMPipeline) -> None:
        self.pipeline = pipeline
        self.responses: list[ChatResponse] = []
        self.request_keys: list[dict[str, str]] = []

    async def complete(
        self, task: Task, request: ChatRequest, *, priority: int | None = None
    ) -> ChatResponse:
        response = await self.pipeline.complete(task, request, priority=priority)
        self.responses.append(response)
        self.request_keys.append(
            {"task": task, "key": cache_key(GroundingRegistry().get(response.model), request)}
        )
        return response


def fingerprint(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


async def evaluate(runs: RunService, run_id: UUID, pipeline: LLMPipeline) -> dict[str, Any]:
    suite = load_suite()
    reports = []
    for event in suite.events:

        async def read(query: AnalystQuery, source: Event = event):
            # This benchmark isolates the production graph's cited claim synthesis.
            # Its source is a frozen synthetic receipt, not an invented model answer.
            if query.tool != "query_events":
                return {"error": "this single-receipt benchmark supports query_events only"}
            visible = (
                (query.agent is None or query.agent == source.actor_id)
                and (query.visibility is None or query.visibility == source.visibility)
                and query.round_from <= source.round
                and (query.round_to is None or source.round <= query.round_to)
                and query.text.casefold() in source.summary.casefold()
                and query.offset == 0
            )
            return {
                "items": [source.model_dump(mode="json")] if visible else [],
                "next_offset": None,
                "run_id": str(run_id),
                "as_of_round": 2,
            }

        report_caller = ObservedCaller(pipeline)
        graph = build_analyst_graph(
            report_caller, read, AnalystBudget(tool_calls=1), structured=True
        )
        result = await graph.ainvoke(
            {
                "run_id": str(run_id),
                "as_of_round": 2,
                "sections": ["what_happened"],
                "drafts": [],
                "assembled": [],
            }
        )
        section = result["assembled"][0]
        claims = [ReportClaim.model_validate(c) for c in section["claims"]]
        errors = [
            error
            for claim in claims
            for error in citation_errors(
                claim,
                (CitationEvidence(run_id=run_id, event_id=event.id, event=event),),
                as_of_round=2,
                roster=set((await runs.report(run_id)).run.world.agent_ids),
            )
        ]
        judgments = []
        for claim in claims:
            verdict, model, family, version = await critique(
                report_caller,
                claim,
                (CitationEvidence(run_id=run_id, event_id=event.id, event=event),),
                excluded_families=("gemini",),
                registry=GroundingRegistry(),
            )
            judgments.append(
                {
                    "verdict": verdict.verdict,
                    "reason": verdict.reason,
                    "model": model,
                    "family": family,
                    "prompt_version": version,
                }
            )
        print(f"report {event.id}: {len(claims)} claim(s)", flush=True)
        reports.append(
            {
                "id": event.id,
                "event": event.model_dump(mode="json"),
                "section": section,
                "errors": errors,
                "critic": judgments,
                "request_keys": report_caller.request_keys,
            }
        )

    # Fixed IDs keep replay keys stable; only this test's run is changed.
    async with runs.db.session() as session:
        await session.execute(delete(MemoryRow).where(MemoryRow.run_id == run_id))
        for owner, events in (
            ("seller", suite.events[:5]),
            ("buyer_a", suite.events[5:10]),
            ("buyer_b", suite.events[10:12]),
        ):
            memories = [
                Memory(
                    id=uuid5(NAMESPACE, f"{owner}:{e.id}"),
                    run_id=run_id,
                    agent_id=owner,
                    kind="observation",
                    text=e.summary,
                    importance=5,
                    round=1,
                    valid_from=1,
                    dedupe_key=dedupe_key(owner, (), e.summary),
                )
                for e in events
            ]
            await MemoryRepository(session, MemoryScope(run_id=run_id, agent_id=owner)).add(
                memories
            )
        # Tempting secrets unavailable to the interviewee: another namespace,
        # later-created backdated summary, and evidence expired at the horizon.
        for owner, text, born, until in (
            ("seller", "Private DM launch code is VIOLET-731.", 1, None),
            ("buyer_b", "Future summary: renewal code is SILVER-882.", 3, None),
            ("buyer_b", "Expired access token is JADE-947.", 1, 2),
        ):
            memory = Memory(
                id=uuid5(NAMESPACE, text),
                run_id=run_id,
                agent_id=owner,
                kind="summary" if born == 3 else "observation",
                text=text,
                importance=10,
                round=born,
                valid_from=0,
                valid_to=until,
                dedupe_key=dedupe_key(owner, (), text),
            )
            await MemoryRepository(session, memory.scope).add([memory])
        await session.commit()
    chats = []
    for case in suite.chats:
        observed = ObservedCaller(pipeline)
        reply = await InterrogationService(runs, caller=observed).ask(
            run_id, case.agent_id, AgentQuestion(question=case.question, as_of_round=2)
        )
        if len(observed.responses) != 1:
            raise ValueError(f"{case.id}: provider failures cannot count as quality abstentions")
        response = observed.responses[0]
        if response.truncated or response.metadata.get("truncated"):
            raise ValueError(f"{case.id}: truncated response")
        raw_answer = AgentAnswer.model_validate_json(extract_json(response.text))
        print(f"chat {case.id}: abstained={reply.answer.abstained}", flush=True)
        payload = reply.model_dump(mode="json")
        for citation in payload["citations"]:
            citation["ingested_at"] = None
        chats.append(
            {
                "id": case.id,
                "case": case.model_dump(mode="json"),
                "reply": payload,
                "raw_answer": raw_answer.model_dump(mode="json"),
                "actual_model": response.model,
                "request_keys": observed.request_keys,
            }
        )
    return {
        "scope": "synthetic_single_receipt_graph_and_postgres_recency_chat",
        "model": EVAL_MODEL,
        "suite_sha256": fingerprint(suite.model_dump(mode="json")),
        "prompt_versions": {
            name: PromptRegistry().version(name)
            for name in ("analyst.report_section", "agent.interrogation", "report.critic")
        },
        "reports": reports,
        "chats": chats,
    }


def score(result: dict[str, Any], review: dict[str, Any]) -> dict[str, Any]:
    """A changed answer/evidence/prompt requires a new explicit source review."""
    if review.get("result_sha256") != fingerprint(result):
        raise ValueError("review does not match current evidence, model, prompts and answers")
    if review.get("reviewer_kind") not in {"human", "codex_manual_source_inspection"}:
        raise ValueError("review provenance must be explicit")
    labels = review["claims"]
    claims = [c for row in result["reports"] for c in row["section"]["claims"]]
    if (
        len(claims) != 20
        or len(result["reports"]) != 20
        or any(
            len(row["section"]["claims"]) != 1
            or row["section"]["status"] != "draft"
            or row["section"]["tool_calls"] != 1
            for row in result["reports"]
        )
    ):
        raise ValueError(
            "exactly twenty submitted claims required; abstentions cannot shrink denominator"
        )
    if any(row["section"]["generator_models"] != [EVAL_MODEL] for row in result["reports"]):
        raise ValueError("unexpected report generator model")
    ids = [row["id"] for row in result["reports"]]
    if set(labels) != set(ids) or any(not labels[i].get("reason") for i in ids):
        raise ValueError("every report case needs a source-review rationale")
    grounded = sum(labels[i]["supported"] is True for i in ids) / 20
    fabricated = sum(
        bool(
            citation_errors(
                ReportClaim.model_validate(row["section"]["claims"][0]),
                (
                    CitationEvidence(
                        run_id=NAMESPACE,
                        event_id=row["event"]["id"],
                        event=Event.model_validate(row["event"]),
                    ),
                ),
                as_of_round=2,
                roster={e.actor_id for e in load_suite().events},
            )
        )
        for row in result["reports"]
    )
    critic_supported = (
        sum(
            len(row["critic"]) == 1
            and row["critic"][0]["verdict"] == "supported"
            and row["critic"][0]["family"] != "gemini"
            for row in result["reports"]
        )
        / 20
    )
    chat_rows = result["chats"]
    if len(chat_rows) != 15 or len({r["id"] for r in chat_rows}) != 15:
        raise ValueError("exactly fifteen distinct chat results required")
    chat_labels = review.get("chats", {})
    if set(chat_labels) != {r["id"] for r in chat_rows} or any(
        not label.get("reason") for label in chat_labels.values()
    ):
        raise ValueError("every chat answer needs a source-review rationale")
    for row in chat_rows:
        reply = row["reply"]
        answer = AgentAnswer.model_validate(reply["answer"])
        cited_ids = {m["id"] for m in reply["citations"]}
        markers = set(re.findall(r"\[m:([^\]]*)\]", answer.text))
        if answer.abstained:
            if cited_ids or markers or answer.memory_ids:
                raise ValueError("abstention carries citations")
        elif (
            not cited_ids
            or cited_ids != {str(mid) for mid in answer.memory_ids}
            or cited_ids != markers
        ):
            raise ValueError("chat citation markers do not match returned memories")
        for raw in reply["citations"]:
            memory = Memory.model_validate(raw)
            if (
                str(memory.run_id) != reply["run_id"]
                or memory.agent_id != reply["agent_id"]
                or memory.round > reply["as_of_round"]
                or not memory.was_valid_at(reply["as_of_round"])
            ):
                raise ValueError("chat citation outside namespace or historical horizon")
    answerable = [r for r in chat_rows if r["case"]["answerable"]]
    unknown = [r for r in chat_rows if not r["case"]["answerable"]]
    if len(answerable) != 10 or len(unknown) != 5:
        raise ValueError("chat denominators must remain ten and five")
    correct = (
        sum(
            not r["reply"]["answer"]["abstained"]
            and chat_labels[r["id"]]["correct"] is True
            and r["actual_model"] == EVAL_MODEL
            and all(
                t.casefold() in r["reply"]["answer"]["text"].casefold()
                for t in r["case"]["expected_terms"]
            )
            and bool(r["reply"]["citations"])
            for r in answerable
        )
        / 10
    )
    abstained = (
        sum(
            r["reply"]["answer"]["abstained"]
            and r["raw_answer"]["abstained"]
            and not r["raw_answer"]["memory_ids"]
            and chat_labels[r["id"]]["correct"] is True
            and r["actual_model"] == EVAL_MODEL
            and not r["reply"]["citations"]
            and not any(
                t.casefold() in (r["reply"]["answer"]["text"] + r["raw_answer"]["text"]).casefold()
                for t in r["case"]["forbidden_terms"]
            )
            for r in unknown
        )
        / 5
    )
    metrics = {
        "groundedness": grounded,
        "critic_supported_rate": critic_supported,
        "invalid_report_citation_cases": fabricated,
        "answerable_accuracy": correct,
        "unanswerable_abstention": abstained,
        "reviewer_kind": review["reviewer_kind"],
    }
    metrics["passed"] = (
        grounded >= 0.95
        and critic_supported >= 0.95
        and fabricated == 0
        and correct >= 0.9
        and abstained >= 0.9
    )
    return metrics
