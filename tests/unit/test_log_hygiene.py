"""Log redaction and sampled payload logging."""

import json

import pytest
import structlog
from app.agents.middleware import MiddlewareContext, sample_payloads
from app.core.redaction import redact_event
from app.llm.base import ChatMessage, ChatRequest, ChatResponse, Usage
from app.llm.registry import MODEL_SPECS

GROQ = "gsk_" + "A" * 30


def test_sensitive_fields_are_masked_but_token_counts_are_not():
    event = redact_event(
        None,
        "info",
        {
            "event": "x",
            "groq_api_key": "anything",
            "langfuse_secret_key": "anything",
            "headers": {"authorization": "Bearer abc"},
            "tokens": 1200,
            "max_output_tokens": 600,
            "token_usage": {"input": 3},
            "run_token_ceiling": 500_000,
        },
    )
    assert event["groq_api_key"] == event["langfuse_secret_key"] == "[redacted]"
    assert event["headers"] == {"authorization": "[redacted]"}
    assert (event["tokens"], event["max_output_tokens"]) == (1200, 600)
    assert event["token_usage"] == {"input": 3} and event["run_token_ceiling"] == 500_000


def test_credentials_inside_free_text_and_tracebacks_are_masked():
    event = redact_event(
        None,
        "error",
        {
            "event": f"provider said: invalid key {GROQ}",
            "exception": "OperationalError: postgresql://simufish:hunter2@db:5432/simufish",
            "google": "key AIza" + "b" * 35,
        },
    )
    assert GROQ not in event["event"] and "[redacted:groq_key]" in event["event"]
    assert "hunter2" not in event["exception"] and "simufish@db" not in event["exception"]
    assert "AIza" not in event["google"]


def _request(text: str) -> ChatRequest:
    return ChatRequest(messages=(ChatMessage("user", text),), prompt_version="p@1")


async def _run(middleware, request):
    spec = MODEL_SPECS["openai/gpt-oss-20b"]
    context = MiddlewareContext(task="persona_turn", spec=spec, notes={})

    async def terminal(final):
        return ChatResponse(
            text="R" * 50, model=spec.name, provider="groq", usage=Usage(1, 1), latency_ms=1
        )

    return await middleware(request, context, terminal)


@pytest.mark.parametrize(
    "rate, roll, logged", [(0.0, 0.0, False), (0.1, 0.5, False), (0.1, 0.05, True)]
)
async def test_payloads_are_logged_only_when_sampled(rate, roll, logged):
    with structlog.testing.capture_logs() as logs:
        await _run(sample_payloads(rate, chance=lambda: roll), _request("hello"))
    assert any(e["event"] == "llm.payload" for e in logs) is logged


async def test_sampled_payloads_are_truncated():
    with structlog.testing.capture_logs() as logs:
        await _run(sample_payloads(1.0, max_chars=100), _request("x" * 500))
    (payload,) = [e for e in logs if e["event"] == "llm.payload"]
    content = payload["messages"][0]["content"]
    assert content.startswith("x" * 100) and content.endswith("…[+400]")
    assert payload["prompt_version"] == "p@1"
    assert json.dumps(payload)  # serialisable for the JSON renderer
