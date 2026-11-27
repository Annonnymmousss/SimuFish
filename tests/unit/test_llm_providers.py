"""The adapter's response handling, exercised with a stub chat model (no network)."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest
from app.core.config import Settings
from app.llm.base import ChatMessage, ChatProvider, ChatRequest, Sampling
from app.llm.errors import (
    ContentBlockedError,
    DailyQuotaExhaustedError,
    MalformedResponseError,
    ProviderNotConfiguredError,
    ProviderTimeoutError,
    RateLimitedError,
)
from app.llm.providers import LangChainChatProvider, ModelBuilder
from app.llm.registry import MODEL_SPECS, ModelSpec
from langchain_core.messages import AIMessage

SPEC = MODEL_SPECS["openai/gpt-oss-20b"]
REQUEST = ChatRequest(messages=(ChatMessage(role="user", content="two words about memory"),))


class StubModel:
    """Stands in for a LangChain BaseChatModel."""

    def __init__(self, result: Any, *, delay: float = 0.0) -> None:
        self.result = result
        self.delay = delay
        self.calls = 0

    async def ainvoke(self, messages: list[Any], **_: Any) -> Any:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def provider_for(result: Any, *, delay: float = 0.0, **overrides: Any) -> tuple[Any, Any]:
    settings = Settings(**{"groq_api_key": "test-key", "llm_request_timeout_s": 0.05, **overrides})
    built: list[StubModel] = []

    def builder(*_: Any) -> Any:
        model = StubModel(result, delay=delay)
        built.append(model)
        return model

    return LangChainChatProvider(SPEC, settings, cast(ModelBuilder, builder)), built


async def test_successful_call_reports_text_usage_and_latency() -> None:
    message = AIMessage(
        content="persistent recall",
        usage_metadata={"input_tokens": 11, "output_tokens": 3, "total_tokens": 14},
        response_metadata={"finish_reason": "stop"},
    )
    provider, _ = provider_for(message)
    response = await provider.complete(REQUEST)

    assert response.text == "persistent recall"
    assert (response.model, response.provider) == (SPEC.name, "groq")
    assert (response.usage.input_tokens, response.usage.output_tokens) == (11, 3)
    assert response.usage.estimated is False
    assert response.usage.total_tokens == 14
    assert response.latency_ms >= 0
    assert response.truncated is False


async def test_usage_is_estimated_when_the_provider_omits_it() -> None:
    provider, _ = provider_for(AIMessage(content="abcdefgh"))
    usage = (await provider.complete(REQUEST)).usage
    assert usage.estimated is True
    assert usage.output_tokens == 2  # 8 chars / 4


async def test_usage_falls_back_to_openai_style_token_usage() -> None:
    message = AIMessage(
        content="ok",
        response_metadata={"token_usage": {"prompt_tokens": 7, "completion_tokens": 2}},
    )
    provider, _ = provider_for(message)
    usage = (await provider.complete(REQUEST)).usage
    assert (usage.input_tokens, usage.output_tokens, usage.estimated) == (7, 2, False)


async def test_list_content_blocks_are_flattened_and_thinking_dropped() -> None:
    message = AIMessage(
        content=[
            {"type": "thinking", "text": "hmm"},
            {"type": "text", "text": "visible "},
            {"type": "text", "text": "answer"},
        ]
    )
    provider, _ = provider_for(message)
    assert (await provider.complete(REQUEST)).text == "visible answer"


async def test_hitting_the_token_ceiling_is_flagged_not_hidden() -> None:
    message = AIMessage(content="truncated...", response_metadata={"finish_reason": "length"})
    provider, _ = provider_for(message)
    response = await provider.complete(REQUEST)
    assert response.truncated is True
    assert response.finish_reason == "length"


async def test_safety_stop_raises_content_blocked() -> None:
    message = AIMessage(content="", response_metadata={"finish_reason": "SAFETY"})
    provider, _ = provider_for(message)
    with pytest.raises(ContentBlockedError) as caught:
        await provider.complete(REQUEST)
    assert caught.value.retryable is False


async def test_empty_completion_raises_malformed_response() -> None:
    provider, _ = provider_for(AIMessage(content="   "))
    with pytest.raises(MalformedResponseError) as caught:
        await provider.complete(REQUEST)
    assert caught.value.retryable is True


async def test_an_empty_completion_caused_by_truncation_is_not_retryable() -> None:
    """A reasoning model starved of output budget fails identically every time."""
    message = AIMessage(content="", response_metadata={"finish_reason": "length"})
    provider, _ = provider_for(message)
    with pytest.raises(MalformedResponseError) as caught:
        await provider.complete(REQUEST)

    assert caught.value.retryable is False
    assert "raise max_output_tokens" in caught.value.message


async def test_provider_exception_is_classified() -> None:
    provider, _ = provider_for(RuntimeError("429 rate limit reached, retry after 2 seconds"))
    with pytest.raises(RateLimitedError) as caught:
        await provider.complete(REQUEST)
    assert caught.value.retry_after_s == 2.0


@pytest.mark.parametrize("window", ["tokens per day (TPD)", "requests per day (RPD)"])
async def test_daily_quota_does_not_retry_as_a_minute_limit(window: str) -> None:
    provider, _ = provider_for(RuntimeError(f"429 rate limit reached on {window}"))
    with pytest.raises(DailyQuotaExhaustedError) as caught:
        await provider.complete(REQUEST)
    assert not caught.value.retryable
    assert "tokens per day" not in caught.value.message


async def test_a_slow_provider_times_out_with_our_own_error() -> None:
    provider, _ = provider_for(AIMessage(content="too late"), delay=0.2)
    with pytest.raises(ProviderTimeoutError):
        await provider.complete(REQUEST)


async def test_per_request_timeout_overrides_the_setting() -> None:
    provider, _ = provider_for(AIMessage(content="in time"), delay=0.1)
    response = await provider.complete(ChatRequest(messages=REQUEST.messages, timeout_s=5.0))
    assert response.text == "in time"


async def test_clients_are_cached_per_sampling_combination() -> None:
    provider, built = provider_for(AIMessage(content="ok"))
    await provider.complete(ChatRequest(messages=REQUEST.messages, temperature=0.2))
    await provider.complete(ChatRequest(messages=REQUEST.messages, temperature=0.2))
    assert len(built) == 1
    await provider.complete(ChatRequest(messages=REQUEST.messages, temperature=0.9))
    assert len(built) == 2


def test_seed_is_dropped_for_models_that_cannot_honour_it() -> None:
    """A truthful cache key: two calls differing only by an ignored seed must share a client."""
    seedless = ModelSpec(
        name="seedless",
        provider="ollama",
        family="test",
        context_tokens=4096,
        supports_tools=False,
        supports_structured_output=False,
    )
    seen: list[Sampling] = []

    def builder(_spec: Any, _settings: Any, sampling: Sampling) -> Any:
        seen.append(sampling)
        return StubModel(AIMessage(content="ok"))

    provider = LangChainChatProvider(seedless, Settings(), cast(ModelBuilder, builder))
    provider.chat_model(Sampling(seed=42))
    provider.chat_model(Sampling(seed=99))
    assert seen == [Sampling(0.2, None, None)]
    assert MODEL_SPECS["openai/gpt-oss-20b"].supports_seed is True


def test_fixed_sampling_models_collapse_to_one_client() -> None:
    """Temperature is ignored by these models, so varying it must not fan out clients."""
    fixed = ModelSpec(
        name="fixed",
        provider="ollama",
        family="test",
        context_tokens=4096,
        supports_temperature=False,
    )
    seen: list[Sampling] = []

    def builder(_spec: Any, _settings: Any, sampling: Sampling) -> Any:
        seen.append(sampling)
        return StubModel(AIMessage(content="ok"))

    provider = LangChainChatProvider(fixed, Settings(), cast(ModelBuilder, builder))
    provider.chat_model(Sampling(temperature=0.1))
    provider.chat_model(Sampling(temperature=1.4))
    assert len(seen) == 1


def test_oversized_output_request_is_clamped_to_the_model_ceiling() -> None:
    """Asking a model for more output than it can produce must not 400 at the provider."""
    seen: list[Sampling] = []

    def builder(_spec: Any, _settings: Any, sampling: Sampling) -> Any:
        seen.append(sampling)
        return StubModel(AIMessage(content="ok"))

    provider = LangChainChatProvider(SPEC, Settings(groq_api_key="k"), cast(ModelBuilder, builder))
    provider.chat_model(Sampling(max_output_tokens=10**9))
    assert seen[0].max_output_tokens == SPEC.max_output_tokens


def test_missing_credentials_fail_fast_with_a_fix_instruction() -> None:
    with pytest.raises(ProviderNotConfiguredError, match="SIMUFISH_GROQ_API_KEY"):
        LangChainChatProvider(
            SPEC, Settings(groq_api_key=None), cast(ModelBuilder, lambda *_: StubModel(None))
        )


def test_adapter_satisfies_the_chat_provider_protocol() -> None:
    provider, _ = provider_for(AIMessage(content="ok"))
    assert isinstance(provider, ChatProvider)


def test_request_validates_its_own_inputs() -> None:
    with pytest.raises(ValueError, match="at least one message"):
        ChatRequest(messages=())
    with pytest.raises(ValueError, match="temperature"):
        ChatRequest(messages=REQUEST.messages, temperature=3.0)
