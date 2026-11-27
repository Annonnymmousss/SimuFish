"""Tracing: span names, GenAI attributes, nesting, and silence when disabled."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from app.core.config import Settings
from app.core.tracing import configure_tracing, langfuse_headers
from app.llm.budget import call_context
from langchain_core.messages import AIMessage
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from tests.unit.test_llm_router import REQUEST, build_router

_EXPORTER = InMemorySpanExporter()


@pytest.fixture(scope="session")
def _recording_provider() -> Any:
    """One provider for the whole session.

    OpenTelemetry's proxy tracer caches the first real provider it resolves, and
    modules take their tracer at import time — so swapping providers per test
    silently sends spans to the first exporter. Install once, clear per test.
    """
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(_EXPORTER))
    trace._TRACER_PROVIDER = provider
    yield provider
    provider.shutdown()


@pytest.fixture
def spans(_recording_provider: Any) -> Any:
    _EXPORTER.clear()
    return _EXPORTER


def _by_name(exporter: InMemorySpanExporter, name: str) -> Any:
    return next(span for span in exporter.get_finished_spans() if span.name == name)


# ----------------------------------------------------------------- configuration


def test_langfuse_auth_is_basic_over_the_two_keys() -> None:
    headers = langfuse_headers("pk-lf-1", "sk-lf-2")
    token = headers["Authorization"].removeprefix("Basic ")
    assert base64.b64decode(token).decode() == "pk-lf-1:sk-lf-2"
    assert headers["x-langfuse-ingestion-version"] == "4"


def test_tracing_stays_off_without_keys() -> None:
    assert configure_tracing(Settings(otel_enabled=True, langfuse_public_key=None)) is False
    assert configure_tracing(Settings(otel_enabled=False)) is False


def test_langsmith_is_configured_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    configure_tracing(
        Settings(
            otel_enabled=False,
            langsmith_enabled=True,
            langsmith_api_key="lsv2-test",
            langsmith_project="simufish-test",
            langsmith_sampling_rate=0.25,
        )
    )
    import os

    assert os.environ["LANGSMITH_TRACING"] == "true"
    assert os.environ["LANGSMITH_PROJECT"] == "simufish-test"
    # Sampling is what keeps a 5k/month free tier usable.
    assert os.environ["LANGSMITH_TRACING_SAMPLING_RATE"] == "0.25"


def test_langsmith_is_explicitly_disabled_when_not_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    configure_tracing(Settings(langsmith_enabled=False))
    import os

    assert os.environ["LANGSMITH_TRACING"] == "false"


# ------------------------------------------------------------------- the spans


async def test_a_routed_call_produces_a_nested_annotated_trace(spans: Any) -> None:
    router, _ = build_router(
        {
            "openai/gpt-oss-20b": [
                AIMessage(
                    content="price",
                    usage_metadata={"input_tokens": 80, "output_tokens": 20, "total_tokens": 100},
                    response_metadata={"finish_reason": "stop"},
                )
            ]
        }
    )

    with call_context(agent_id="investor_1"):
        await router.complete("persona_turn", REQUEST)

    parent = _by_name(spans, "simufish.llm.persona_turn")
    child = _by_name(spans, "simufish.llm.attempt")

    assert child.parent.span_id == parent.context.span_id, "attempts must nest under the call"
    assert parent.attributes["gen_ai.operation.name"] == "chat"
    assert parent.attributes["gen_ai.response.model"] == "openai/gpt-oss-20b"
    assert parent.attributes["gen_ai.system"] == "groq"
    assert parent.attributes["gen_ai.usage.input_tokens"] == 80
    assert parent.attributes["gen_ai.usage.output_tokens"] == 20
    assert parent.attributes["simufish.task"] == "persona_turn"
    assert parent.attributes["simufish.agent_id"] == "investor_1"
    assert parent.attributes["simufish.cache_hit"] is False
    assert parent.attributes["simufish.attempts"] == 1
    assert parent.attributes["simufish.cost_usd"] > 0
    assert parent.attributes["simufish.route"] == "openai/gpt-oss-20b:ok"


async def test_a_failover_is_visible_in_the_trace(spans: Any) -> None:
    router, _ = build_router({"openai/gpt-oss-20b": [RuntimeError("503 unavailable")]})
    await router.complete("persona_turn", REQUEST)

    parent = _by_name(spans, "simufish.llm.persona_turn")
    attempts = [s for s in spans.get_finished_spans() if s.name == "simufish.llm.attempt"]

    assert parent.attributes["simufish.failed_over"] is True
    assert "provider_unavailable" in parent.attributes["simufish.route"]
    failed = [s for s in attempts if s.status.status_code is StatusCode.ERROR]
    assert len(failed) == 3, "each failed provider call is its own errored span"


async def test_a_total_failure_marks_the_span_as_an_error(spans: Any) -> None:
    router, _ = build_router(
        {
            "openai/gpt-oss-20b": [RuntimeError("503 unavailable")],
            "gemini-3.5-flash-lite": [RuntimeError("500 internal")],
            "qwen3:8b": [RuntimeError("connection refused")],
        }
    )
    with pytest.raises(Exception, match="No model could serve"):
        await router.complete("persona_turn", REQUEST)

    parent = _by_name(spans, "simufish.llm.persona_turn")
    assert parent.status.status_code is StatusCode.ERROR
    assert parent.attributes["simufish.error_code"] == "all_candidates_failed"
    assert parent.attributes["simufish.route"].count("->") == 2, "every candidate is listed"
    assert parent.events, "the exception is recorded on the span"


async def test_the_prompt_version_travels_into_the_trace(spans: Any) -> None:
    from app.llm.base import ChatRequest

    router, _ = build_router({})
    request = ChatRequest(messages=REQUEST.messages, prompt_version="persona.turn@abc123")
    await router.complete("persona_turn", request)

    parent = _by_name(spans, "simufish.llm.persona_turn")
    assert parent.attributes["simufish.prompt_version"] == "persona.turn@abc123"


async def test_instrumented_code_is_silent_when_tracing_is_off() -> None:
    """No provider installed means no-op spans — and no conditionals in the router."""
    router, _ = build_router({})
    await router.complete("persona_turn", REQUEST)  # must not raise


async def test_persona_runtime_attributes_its_scoped_call(spans: Any) -> None:
    from app.agents.middleware import LLMPipeline
    from app.agents.personas import AgentFactory
    from app.llm.registry import TASK_MODELS

    from tests.unit.test_personas import SCOPE, WAIT, MemoryHandle, context, profile

    router, _ = build_router({TASK_MODELS["persona_turn"]: [WAIT]}, llm_mode="live")
    agent = AgentFactory(LLMPipeline(router)).create(profile(), MemoryHandle())
    await agent.turn(context(3))
    parent = _by_name(spans, "simufish.llm.persona_turn")
    assert parent.attributes["simufish.run_id"] == str(SCOPE.run_id)
    assert parent.attributes["simufish.agent_id"] == SCOPE.agent_id
    assert parent.attributes["simufish.prompt_version"].startswith("persona.turn@")
    [entry] = await router.ledger.entries_for_run(SCOPE.run_id)
    assert entry.agent_id == SCOPE.agent_id
    assert entry.prompt_version == parent.attributes["simufish.prompt_version"]


async def test_referee_narration_keeps_run_and_actor_attribution(spans: Any) -> None:
    from uuid import UUID

    from app.agents.middleware import LLMPipeline
    from app.agents.narration import narrate
    from app.domain.events import Event
    from app.llm.registry import TASK_MODELS

    router, _ = build_router(
        {
            TASK_MODELS["narration"]: [
                AIMessage(content='{"text":"The recorded trade completed."}'),
            ]
        },
        llm_mode="live",
    )
    event = Event(
        id="resolved_trade",
        round=1,
        actor_id="buyer_a",
        visibility="private",
        summary="The buyer purchased a unit.",
    )
    await narrate(LLMPipeline(router), run_id=UUID(int=900), event=event)
    span = _by_name(spans, "simufish.llm.narration")
    assert span.attributes["simufish.agent_id"] == "buyer_a"
    assert span.attributes["simufish.run_id"] == str(UUID(int=900))
    assert span.attributes["simufish.prompt_version"].startswith("referee.narrate@")
