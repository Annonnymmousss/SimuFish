"""The response cache: key stability, the three modes, and what invalidates a recording."""

from __future__ import annotations

import pytest
from app.llm.base import ChatMessage, ChatRequest, ChatResponse, Usage
from app.llm.cache import InMemoryCacheStore, ResponseCache, cache_key
from app.llm.errors import CacheMissError
from app.llm.registry import MODEL_SPECS, ModelSpec

SPEC = MODEL_SPECS["openai/gpt-oss-20b"]
LITE = MODEL_SPECS["gemini-3.5-flash-lite"]  # fixed sampling: ignores temperature
REQUEST = ChatRequest(messages=(ChatMessage(role="user", content="why churn?"),))

RESPONSE = ChatResponse(
    text="price",
    model=SPEC.name,
    provider="groq",
    usage=Usage(input_tokens=11, output_tokens=3),
    latency_ms=812.5,
    finish_reason="stop",
)


def request(**overrides: object) -> ChatRequest:
    base = {
        "messages": REQUEST.messages,
        "temperature": 0.2,
        "max_output_tokens": None,
        "seed": None,
        "prompt_version": None,
    }
    return ChatRequest(**{**base, **overrides})  # type: ignore[arg-type]


# ------------------------------------------------------------------- the key


def test_the_same_request_always_hashes_the_same() -> None:
    assert cache_key(SPEC, request()) == cache_key(SPEC, request())


@pytest.mark.parametrize(
    "overrides",
    [
        {"messages": (ChatMessage(role="user", content="why else?"),)},
        {"temperature": 0.9},
        {"max_output_tokens": 256},
        {"seed": 7},
        {"prompt_version": "persona.v2"},
    ],
    ids=["prompt", "temperature", "max_tokens", "seed", "prompt_version"],
)
def test_anything_that_can_change_the_answer_changes_the_key(overrides: dict[str, object]) -> None:
    assert cache_key(SPEC, request(**overrides)) != cache_key(SPEC, request())


def test_editing_a_prompt_template_invalidates_its_recordings() -> None:
    """prompt_version in the key is what stops a stale replay after a prompt edit."""
    v1 = cache_key(SPEC, request(prompt_version="persona.v1"))
    v2 = cache_key(SPEC, request(prompt_version="persona.v2"))
    assert v1 != v2


def test_different_models_never_share_an_entry() -> None:
    assert cache_key(SPEC, request()) != cache_key(LITE, request())


def test_a_parameter_the_model_ignores_does_not_fragment_the_cache() -> None:
    """Flash-Lite ignores temperature, so two temperatures must hit one entry."""
    assert cache_key(LITE, request(temperature=0.1)) == cache_key(LITE, request(temperature=1.3))
    # ...while a model that honours it keeps them separate.
    assert cache_key(SPEC, request(temperature=0.1)) != cache_key(SPEC, request(temperature=1.3))


def test_an_oversized_output_request_hits_the_clamped_entry() -> None:
    ceiling = SPEC.max_output_tokens
    assert ceiling
    assert cache_key(SPEC, request(max_output_tokens=10**9)) == cache_key(
        SPEC, request(max_output_tokens=ceiling)
    )


# ------------------------------------------------------------------ the modes


async def test_live_mode_records_but_never_replays() -> None:
    store = InMemoryCacheStore()
    cache = ResponseCache("live", store)

    await cache.put(SPEC, request(), RESPONSE)
    assert len(store.entries) == 1
    assert cache.reads is False
    assert await cache.get(SPEC, request()) is None
    assert cache.may_call_provider is True


async def test_cache_first_replays_when_recorded_and_calls_when_not() -> None:
    cache = ResponseCache("cache_first", InMemoryCacheStore())

    assert await cache.get(SPEC, request()) is None
    assert cache.may_call_provider is True

    await cache.put(SPEC, request(), RESPONSE)
    replayed = await cache.get(SPEC, request())
    assert replayed is not None
    assert replayed.text == "price"


async def test_replay_only_refuses_to_reach_a_provider() -> None:
    cache = ResponseCache("replay_only", InMemoryCacheStore())
    assert cache.may_call_provider is False

    error = cache.miss(SPEC, request())
    assert isinstance(error, CacheMissError)
    assert error.retryable is False
    assert "make record" in error.message, "the error must name the fix"


async def test_without_a_store_caching_is_off_whatever_the_mode() -> None:
    """Unit tests build routers without a store and must still reach their stubs."""
    for mode in ("live", "cache_first", "replay_only"):
        cache = ResponseCache(mode)
        assert cache.enabled is False
        assert cache.reads is False
        assert cache.may_call_provider is True
        assert await cache.get(SPEC, request()) is None
        await cache.put(SPEC, request(), RESPONSE)  # a no-op, not an error


# ------------------------------------------------------------- what is replayed


async def test_a_replay_carries_usage_and_is_marked_as_a_hit() -> None:
    cache = ResponseCache("cache_first", InMemoryCacheStore())
    await cache.put(SPEC, request(), RESPONSE)
    replayed = await cache.get(SPEC, request())

    assert replayed is not None
    assert (replayed.model, replayed.provider) == (SPEC.name, "groq")
    assert (replayed.usage.input_tokens, replayed.usage.output_tokens) == (11, 3)
    assert replayed.finish_reason == "stop"
    assert replayed.metadata["cache_hit"] is True
    # A replay took no provider time, but the recorded figure stays available.
    assert replayed.latency_ms == 0.0
    assert replayed.metadata["recorded_latency_ms"] == 812.5


async def test_truncation_survives_a_round_trip() -> None:
    """A caller parsing JSON must still learn that the recorded output was cut off."""
    cache = ResponseCache("cache_first", InMemoryCacheStore())
    truncated = ChatResponse(
        text="half",
        model=SPEC.name,
        provider="groq",
        usage=Usage(input_tokens=1, output_tokens=1, estimated=True),
        latency_ms=1.0,
        finish_reason="length",
        truncated=True,
    )
    await cache.put(SPEC, request(), truncated)
    replayed = await cache.get(SPEC, request())

    assert replayed is not None
    assert replayed.truncated is True
    assert replayed.usage.estimated is True


async def test_re_recording_replaces_the_previous_response() -> None:
    store = InMemoryCacheStore()
    cache = ResponseCache("cache_first", store)
    await cache.put(SPEC, request(), RESPONSE)
    await cache.put(
        SPEC,
        request(),
        ChatResponse(
            text="updated",
            model=SPEC.name,
            provider="groq",
            usage=Usage(input_tokens=1, output_tokens=1),
            latency_ms=1.0,
        ),
    )
    replayed = await cache.get(SPEC, request())
    assert replayed is not None and replayed.text == "updated"
    assert len(store.entries) == 1


async def test_the_recorded_request_is_kept_for_debugging() -> None:
    store = InMemoryCacheStore()
    await ResponseCache("live", store).put(SPEC, request(prompt_version="v1"), RESPONSE)
    recorded = next(iter(store.entries.values()))["request"]
    assert recorded["messages"] == [["user", "why churn?"]]
    assert recorded["prompt_version"] == "v1"
    assert recorded["sampling"]["temperature"] == 0.2


def test_unlimited_local_models_still_key_cleanly() -> None:
    local = ModelSpec(name="qwen3:8b", provider="ollama", family="qwen", context_tokens=32_768)
    assert len(cache_key(local, request())) == 64
