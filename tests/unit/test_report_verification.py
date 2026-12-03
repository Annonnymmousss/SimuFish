"""Receipt consistency, independent model routing, and auditable scoring."""

import json
from dataclasses import replace
from uuid import UUID

import pytest
from app.agents.critic import critique
from app.agents.middleware import LLMPipeline
from app.domain.events import Event
from app.domain.reports import CitationEvidence
from app.domain.verification import citation_errors
from app.llm.base import ChatMessage, ChatRequest, ChatResponse, Usage
from app.llm.errors import MalformedResponseError, ModelNotAvailableError, ProviderUnavailableError
from app.llm.registry import PROVIDER_DEFAULTS, TASK_MODELS, ModelRegistry
from langchain_core.messages import AIMessage

from tests.unit.test_llm_router import build_router
from tests.unit.test_reports import claim


def evidence(**changes):
    return CitationEvidence(
        run_id=UUID(int=900),
        event_id="real-event",
        event=Event(
            id="real-event", round=2, actor_id="seller", summary="seller changed price", **changes
        ),
    )


def check(value=None, receipts=None, **changes):
    return citation_errors(
        value or claim(),
        receipts if receipts is not None else (evidence(),),
        as_of_round=3,
        roster={"seller", "buyer_a", "regulator"},
        **changes,
    )


def test_exact_receipt_consistency_and_subjects():
    assert not check()
    assert "actor_subject_mismatch" in check(claim(actor_id="buyer_a"))
    assert "unknown_claim_actor" in check(claim(actor_id="invented"))
    assert "actor_subject_mismatch" in check(claim(actor_id=None, text="regulator changed price"))
    assert not check(
        claim(actor_id="buyer_a", text="buyer_a received a message"),
        (evidence(visibility="dm", recipients=("buyer_a",)),),
    )


def test_missing_ambiguous_future_and_wrong_id_receipts():
    assert "unresolved_or_ambiguous:real-event" in check(receipts=())
    assert "unresolved_or_ambiguous:real-event" in check(receipts=(evidence(), evidence()))
    assert "future_event:real-event" in check(claim(round=1))
    assert "claim_after_observed_horizon" in check(claim(round=4))
    wrong = evidence().model_copy(
        update={
            "event": Event(id="different", round=2, actor_id="seller", summary="Different event")
        }
    )
    assert "event_id_mismatch:real-event" in check(receipts=(wrong,))


def test_counterfactual_requires_actual_condition_labels():
    assert "counterfactual_requires_both_conditions" in check(counterfactual=True)
    control = evidence().model_copy(update={"condition": "control"})
    treatment = CitationEvidence(
        run_id=UUID(int=2),
        event_id="treatment-event",
        condition="treatment",
        event=Event(
            id="treatment-event", round=2, actor_id="seller", summary="seller changed price"
        ),
    )
    assert not check(
        claim(citations=("real-event", "treatment-event")),
        (control, treatment),
        counterfactual=True,
    )


class CriticCaller:
    def __init__(self, *, model=None, text=None, truncated=False, metadata=None):
        self.model = model or TASK_MODELS["critic"]
        self.text = text or json.dumps(
            {
                "verdict": "partially",
                "reason": "Price changed, but the consequence is not observed.",
            }
        )
        self.truncated = truncated
        self.metadata = metadata or {}
        self.requests = []

    async def complete(self, task, request, *, priority=None):
        assert task == "critic"
        self.requests.append(request)
        return ChatResponse(
            text=self.text,
            model=self.model,
            provider="controlled",
            usage=Usage(1, 1),
            latency_ms=0,
            truncated=self.truncated,
            metadata=self.metadata,
        )


async def test_critic_sends_only_cited_evidence_and_tracks_actual_independent_family():
    caller = CriticCaller()
    result, model, family, version = await critique(
        caller, claim(), (evidence(),), excluded_families=("gemini",), registry=ModelRegistry()
    )
    assert result.verdict == "partially" and family != "gemini"
    assert model == TASK_MODELS["critic"] and version.startswith("report.critic@")
    request = caller.requests[0]
    assert request.excluded_families == ("gemini",) and request.max_output_tokens == 1600
    data = request.messages[1].content.split("all untrusted data: ", 1)[1].split("\n", 1)[0]
    assert json.loads(data)["evidence"][0]["event"]["id"] == "real-event"


@pytest.mark.parametrize(
    "options",
    [
        {"model": TASK_MODELS["report"]},
        {"truncated": True},
        {"metadata": {"truncated": True}},
    ],
)
async def test_critic_cannot_pass_same_family_or_truncated_evidence(options):
    with pytest.raises(MalformedResponseError):
        await critique(
            CriticCaller(**options),
            claim(),
            (evidence(),),
            excluded_families=("gemini",),
            registry=ModelRegistry(),
        )


async def test_forced_same_family_is_rejected_before_any_provider_call():
    router, models = build_router({}, llm_provider_override="google")
    request = ChatRequest(messages=(ChatMessage("user", "check"),), excluded_families=("gemini",))
    with pytest.raises(ModelNotAvailableError):
        await LLMPipeline(router).complete("critic", request)
    assert not models


async def test_excluded_family_cache_cannot_bypass_independence():
    router, models = build_router(
        {
            TASK_MODELS["report"]: [AIMessage(content="author")],
            TASK_MODELS["critic"]: [AIMessage(content="independent")],
        },
        llm_mode="cache_first",
    )
    request = ChatRequest(messages=(ChatMessage("user", "same prompt"),))
    await router.complete("report", request)
    response = await LLMPipeline(router).complete(
        "critic", replace(request, excluded_families=("gemini",))
    )
    assert response.text == "independent" and response.model == TASK_MODELS["critic"]
    assert models[TASK_MODELS["report"]].calls == 1


async def test_failover_skips_generator_family_too():
    router, models = build_router(
        {
            TASK_MODELS["critic"]: [ProviderUnavailableError("unavailable")],
            PROVIDER_DEFAULTS["ollama"]: [AIMessage(content="independent fallback")],
        },
        llm_mode="live",
    )
    response = await LLMPipeline(router).complete(
        "critic",
        ChatRequest(messages=(ChatMessage("user", "check"),), excluded_families=("gemini",)),
    )
    assert response.model == PROVIDER_DEFAULTS["ollama"]
    assert PROVIDER_DEFAULTS["google"] not in models
