"""Measure retrieval and optionally actual answers; never consult gold to answer.

Retrieval-only is free of provider calls. Answer mode calls LLMPipeline and
reports a strict reference-match diagnostic, not a calibrated semantic score.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID, uuid5

from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, extract_json
from app.domain.memory import Memory
from app.llm.base import ChatMessage, ChatRequest
from app.llm.errors import CacheMissError, LLMError
from app.memory.packing import pack
from app.memory.retrieval import RetrievalRequest, Retriever
from pydantic import BaseModel, ConfigDict, Field, model_validator

from tests.evals.memory_cases import AbilityCase, MemorySuite, Split
from tests.evals.memory_metrics import (
    exact_answer_correct,
    mean_rankings,
    percentile,
    ranking_score,
)

# Only the prompt/packing representation gets stable UUIDs. Stored rows retain
# their fresh per-run UUIDs so concurrent evaluations remain isolated.
PROMPT_NAMESPACE = UUID("7e0ddc88-8a7d-41b8-ae63-7688d14bc0a9")


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    answer: str | None = Field(max_length=2000)
    citations: list[str]

    @model_validator(mode="after")
    def coherent(self) -> Answer:
        if self.answer is None and self.citations:
            raise ValueError("abstention cannot cite evidence")
        if self.answer is not None and not self.answer.strip():
            raise ValueError("empty answer is not abstention")
        return self


@dataclass(frozen=True)
class Observation:
    ranked: tuple[str, ...]
    packed_ids: tuple[str, ...]
    context: str
    tag_ids: dict[str, str]
    tokens: int
    retrieval_ms: float
    packing_ms: float
    violations: tuple[str, ...]


def observe(
    suite: MemorySuite,
    rows: dict[str, Memory],
    returned: Sequence[Memory],
    *,
    agent: str,
    round_number: int,
    retrieval_ms: float,
) -> Observation:
    labels = {m.id: label for label, m in rows.items()}
    facts = {m.id: m for m in suite.corpus.memories}
    ranked = tuple(labels[m.id] for m in returned)  # unknown IDs fail, never earn credit
    if len(set(ranked)) != len(ranked):
        raise ValueError("retriever returned duplicate IDs")
    # Persistence assigns ingestion/access metadata and embedding_model. Compare
    # the authored evidence fields, not database-generated timestamps.
    content_fields = {
        "id",
        "run_id",
        "agent_id",
        "kind",
        "text",
        "importance",
        "round",
        "source_event_ids",
        "provenance",
        "valid_from",
        "valid_to",
        "superseded_by",
        "dedupe_key",
    }
    violations = tuple(
        label
        for label, memory in zip(ranked, returned, strict=True)
        if not facts[label].eligible(agent, round_number)
        or memory.model_dump(include=content_fields)
        != rows[label].model_dump(include=content_fields)
    )
    started = time.perf_counter()
    # A bad retriever is reported, but its forbidden rows cannot reach an answer prompt.
    safe = [
        memory.model_copy(update={"id": uuid5(PROMPT_NAMESPACE, label)})
        for label, memory in zip(ranked, returned, strict=True)
        if label not in violations
    ]
    packed = pack(safe, budget_tokens=900)
    stable_labels = {uuid5(PROMPT_NAMESPACE, label): label for label in ranked}
    tags = {item.tag: stable_labels[item.memory.id] for item in packed.items}
    return Observation(
        ranked=ranked,
        packed_ids=tuple(tags.values()),
        context=packed.text,
        tag_ids=tags,
        tokens=packed.tokens,
        retrieval_ms=retrieval_ms,
        packing_ms=(time.perf_counter() - started) * 1000,
        violations=violations,
    )


def answer_request(case: AbilityCase, observation: Observation) -> ChatRequest:
    """Exact recorded request; shared by live answering and frozen replay validation."""
    prompt = PromptRegistry().render(
        "memory.eval_answer",
        question=case.question,
        agent=case.agent,
        round_number=case.round,
        context=observation.context,
    )
    return ChatRequest(
        messages=(ChatMessage("user", prompt.text),),
        prompt_version=prompt.version,
        temperature=0.0,
        seed=7,
        max_output_tokens=1200,
        timeout_s=60,
    )


class PipelineAnswerer:
    def __init__(self, pipeline: StructuredCaller) -> None:
        self.pipeline = pipeline

    async def answer(self, case: AbilityCase, observation: Observation) -> dict[str, Any]:
        request = answer_request(case, observation)
        started = time.perf_counter()
        try:
            response = await self.pipeline.complete(
                "persona_turn",
                request,
            )
        except CacheMissError:
            raise  # replay-only must fail, not convert an incomplete recording into a score
        except (LLMError, TimeoutError) as exc:
            return {
                "error": type(exc).__name__,
                "latency_ms": (time.perf_counter() - started) * 1000,
            }
        result: dict[str, Any] = {
            "latency_ms": (time.perf_counter() - started) * 1000,
            "provider_latency_ms": response.latency_ms,
            "recorded_provider_latency_ms": response.metadata.get(
                "recorded_latency_ms", response.latency_ms
            ),
            "model": response.model,
            "provider": response.provider,
            "usage": asdict(response.usage),
            "cache_hit": bool(response.metadata.get("cache_hit", False)),
            "prompt_version": request.prompt_version,
            "raw": response.text,
        }
        try:
            if response.truncated:
                raise ValueError("truncated response")
            answer = Answer.model_validate_json(extract_json(response.text))
            cited = [observation.tag_ids[tag] for tag in answer.citations]
            result.update(answer=answer.answer, citations=cited, error=None)
        except (ValueError, KeyError):
            result["error"] = "invalid_answer_or_citations"
        return result


class PortableReplayAnswerer(PipelineAnswerer):
    """For a validated baseline only: a fresh context may have no recorded answer.

    A cache miss here is not a wrong answer or permission to call a provider.
    The CLI validates every original recording before enabling this behavior.
    """

    async def answer(self, case: AbilityCase, observation: Observation) -> dict[str, Any]:
        try:
            return await super().answer(case, observation)
        except CacheMissError:
            return {"not_scored_reason": "retrieval_context_not_recorded"}


async def evaluate_variant(
    suite: MemorySuite,
    rows: dict[str, Memory],
    build: Callable[[str], Retriever],
    *,
    split: Split,
    answerer: PipelineAnswerer | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    """One configuration on one split. Paired suite requests share a retrieval.

    Gold labels enter only after retrieval/answering. Latency is measured once
    per unique request; reused paired questions do not add fake samples.
    """
    observations: dict[tuple[str, int, str], Observation] = {}

    async def retrieve(agent: str, round_number: int, query: str) -> Observation:
        key = agent, round_number, query
        if key not in observations:
            started = clock()
            results = await build(agent).retrieve(
                RetrievalRequest(query=query, as_of_round=round_number, limit=10, candidates=30)
            )
            elapsed = (clock() - started) * 1000
            observations[key] = observe(
                suite,
                rows,
                [r.memory for r in results],
                agent=agent,
                round_number=round_number,
                retrieval_ms=elapsed,
            )
        return observations[key]

    probes: list[dict[str, Any]] = []
    scores = []
    no_gold_empty = []
    for p in suite.probes:
        if p.split != split:
            continue
        obs = await retrieve(p.agent, p.round, p.query)
        score = ranking_score(obs.ranked, p.relevant)
        if score is not None:
            scores.append(score)
        else:
            no_gold_empty.append(not obs.ranked)
        probes.append(
            {
                "id": p.id,
                "ranked": obs.ranked,
                "packed_ids": obs.packed_ids,
                "context_tokens_estimate": obs.tokens,
                "retrieval_ms": obs.retrieval_ms,
                "packing_ms": obs.packing_ms,
                "metrics": asdict(score) if score else None,
                "forbidden_hits": sorted(set(obs.ranked) & set(p.forbidden)),
                "visibility_violations": obs.violations,
            }
        )
    abilities: list[dict[str, Any]] = []
    for q in suite.questions:
        if q.split != split:
            continue
        obs = await retrieve(q.agent, q.round, q.question)
        evidence_complete = set(q.evidence).issubset(obs.packed_ids) if q.evidence else None
        result = await answerer.answer(q, obs) if answerer else None
        correct = (
            exact_answer_correct(
                q,
                result.get("answer"),
                result.get("citations", []),
                obs.packed_ids,
                error=result.get("error"),
            )
            and not obs.violations
            if result is not None and not result.get("not_scored_reason")
            else None
        )
        abilities.append(
            {
                "id": q.id,
                "dimension": q.dimension,
                "packed_ids": obs.packed_ids,
                "evidence_complete": evidence_complete,
                "answer": result,
                "exact_correct": correct,
            }
        )
    by_dimension = {}
    for dim in ("extraction", "multi_round", "temporal", "knowledge_updates", "abstention"):
        items = [item for item in abilities if item["dimension"] == dim]
        answered = [item for item in items if item["exact_correct"] is not None]
        coverage = [
            item["evidence_complete"] for item in items if item["evidence_complete"] is not None
        ]
        by_dimension[dim] = {
            "count": len(items),
            "scored": len(answered),
            "exact_accuracy": statistics.mean(item["exact_correct"] for item in answered)
            if answered and len(answered) == len(items)
            else None,
            "evidence_complete_rate": statistics.mean(coverage) if coverage else None,
        }
    answered = [item for item in abilities if item["exact_correct"] is not None]
    unscored = len(abilities) - len(answered)
    complete_answers = bool(answered) and not unscored
    abstain = [item for item in answered if item["dimension"] == "abstention"]
    answerable = [item for item in answered if item["dimension"] != "abstention"]
    costs = [obs.tokens for obs in observations.values()]
    timings = [obs.retrieval_ms for obs in observations.values()]
    return {
        "split": split,
        "ranking": mean_rankings(scores),
        "retrieval_no_gold_count": len(no_gold_empty),
        "retrieval_empty_rate_on_no_gold": statistics.mean(no_gold_empty)
        if no_gold_empty
        else None,
        "dimensions": by_dimension,
        "answer_count": len(abilities),
        "answer_scored_count": len(answered),
        "replay_context_drift_count": sum(
            item["answer"] is not None
            and item["answer"].get("not_scored_reason") == "retrieval_context_not_recorded"
            for item in abilities
        ),
        "answer_abstention_rate": statistics.mean(
            item["answer"].get("answer") is None and item["answer"].get("error") is None
            for item in answered
        )
        if complete_answers
        else None,
        "correct_abstention_rate": statistics.mean(item["exact_correct"] for item in abstain)
        if abstain and len(abstain) == sum(i["dimension"] == "abstention" for i in abilities)
        else None,
        "wrong_refusal_rate": statistics.mean(
            item["answer"].get("answer") is None and item["answer"].get("error") is None
            for item in answerable
        )
        if answerable and len(answerable) == sum(i["dimension"] != "abstention" for i in abilities)
        else None,
        "unique_retrievals": len(observations),
        "mean_context_tokens_estimate": statistics.mean(costs),
        "median_context_tokens_estimate": statistics.median(costs),
        "retrieval_p95_ms": percentile(timings, 0.95),
        "packing_p95_ms": percentile([o.packing_ms for o in observations.values()], 0.95),
        "visibility_violations": sum(len(o.violations) for o in observations.values()),
        "probes": probes,
        "abilities": abilities,
    }
