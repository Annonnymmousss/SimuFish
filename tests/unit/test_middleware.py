"""Middleware: request shaping, and why the order is semantic rather than cosmetic."""

from __future__ import annotations

from typing import Any, cast

import pytest
from app.agents.middleware import (
    LLMPipeline,
    Middleware,
    guard_request,
    record_shaping,
    redact,
    scrub_secrets,
    trim_to_context,
)
from app.llm.base import ChatMessage, ChatRequest
from app.llm.cache import InMemoryCacheStore, ResponseCache, cache_key
from app.llm.errors import RequestTooLargeError

from tests.unit.test_llm_router import build_router

SECRET = "sk-abcdefghijklmnop1234567890"


def request(*messages: ChatMessage, **kwargs: Any) -> ChatRequest:
    return ChatRequest(messages=tuple(messages), **kwargs)


def user(text: str) -> ChatMessage:
    return ChatMessage(role="user", content=text)


def pipeline(
    middleware: list[Middleware] | None = None, **router_kwargs: Any
) -> tuple[LLMPipeline, dict[str, Any]]:
    router, models = build_router({}, **router_kwargs)
    return LLMPipeline(router, middleware), models


# --------------------------------------------------------------------- secrets


@pytest.mark.parametrize(
    "text",
    [
        "token is sk-abcdefghijklmnop1234567890",
        "key gsk_ABCDEFGHIJKLMNOPQRSTUVWX",
        "google AQ.Ab8abcdefghijklmnopqrstuvwxyz",
        "langfuse pk-lf-1234abcd-5678",
        "header: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        "api_key = hunter2",
        "PASSWORD: correct-horse",
    ],
    ids=["openai", "groq", "google", "langfuse", "bearer", "labelled", "password"],
)
def test_credentials_are_redacted(text: str) -> None:
    cleaned, count = redact(text)
    assert count >= 1
    assert "[redacted:" in cleaned


def test_simulated_addresses_survive_by_default() -> None:
    """A persona's email is legitimate prompt content; redacting it would corrupt the world."""
    cleaned, count = redact("email priya@acme.test about pricing")
    assert count == 0 and "priya@acme.test" in cleaned
    assert redact("email priya@acme.test", emails=True)[1] == 1


async def test_a_secret_never_reaches_the_provider_cache_or_trace() -> None:
    """The real risk: our cache table and trace backend keep prompts indefinitely."""
    store = InMemoryCacheStore()
    router, models = build_router({}, llm_mode="live")
    router._cache = ResponseCache("live", store)
    pipe = LLMPipeline(router, [scrub_secrets()])

    await pipe.complete("persona_turn", request(user(f"deploy with {SECRET}")))

    sent = models["openai/gpt-oss-20b"].last_messages
    assert SECRET not in sent[0].content, "the provider saw the secret"
    assert "[redacted:openai_key]" in sent[0].content

    recorded = next(iter(store.entries.values()))
    assert SECRET not in str(recorded), "the secret was persisted in the cache"


async def test_a_clean_request_is_passed_through_untouched() -> None:
    pipe, models = pipeline([scrub_secrets()])
    await pipe.complete("persona_turn", request(user("why did the customer churn?")))
    assert models["openai/gpt-oss-20b"].last_messages[0].content == "why did the customer churn?"


# ----------------------------------------------------------------- the window


async def test_an_oversized_prompt_is_trimmed_oldest_first() -> None:
    pipe, models = pipeline([trim_to_context(output_reserve=0)])
    huge = "x" * 200_000  # ~50k tokens each; gpt-oss-20b holds ~131k
    await pipe.complete(
        "persona_turn",
        request(
            ChatMessage(role="system", content="You are a buyer."),
            user(huge),
            user(huge),
            user(huge),
            user("so, decide"),
        ),
    )

    sent = models["openai/gpt-oss-20b"].last_messages
    assert sent[0].type == "system", "the system message is never dropped"
    assert sent[-1].content == "so, decide", "the newest turn is never dropped"
    assert len(sent) < 5


async def test_trimming_reports_what_it_dropped() -> None:
    pipe, _ = pipeline([trim_to_context(output_reserve=0), record_shaping()])
    huge = "x" * 300_000
    response = await pipe.complete("persona_turn", request(user(huge), user(huge), user("now")))

    assert int(cast(int, response.metadata["dropped_messages"])) >= 1


async def test_a_fitting_prompt_is_left_alone() -> None:
    pipe, models = pipeline([trim_to_context()])
    await pipe.complete("persona_turn", request(user("short"), user("also short")))
    assert len(models["openai/gpt-oss-20b"].last_messages) == 2


async def test_a_single_enormous_message_is_truncated_rather_than_dropped() -> None:
    """Dropping the only message would leave nothing to answer."""
    pipe, models = pipeline([trim_to_context(output_reserve=0), record_shaping()])
    response = await pipe.complete("persona_turn", request(user("y" * 2_000_000)))

    sent = models["openai/gpt-oss-20b"].last_messages
    assert len(sent) == 1
    assert "[earlier content trimmed]" in sent[0].content
    assert response.metadata["truncated"] is True


async def test_the_guard_refuses_what_cannot_fit() -> None:
    pipe, models = pipeline([guard_request()])
    with pytest.raises(RequestTooLargeError, match=r"allows"):
        await pipe.complete("persona_turn", request(user("z" * 1_000_000)))
    assert models == {}, "nothing should have been built, let alone called"


async def test_the_guard_honours_an_explicit_cap() -> None:
    pipe, _ = pipeline([guard_request(max_prompt_tokens=10)])
    with pytest.raises(RequestTooLargeError):
        await pipe.complete("persona_turn", request(user("x" * 400)))


# ------------------------------------------------------------ order is semantic


async def test_trim_before_guard_succeeds_and_the_reverse_rejects() -> None:
    """The order-matters proof the phase asks for.

    Same request, same middleware, different order: trimming first fixes the
    prompt, guarding first rejects the very request trimming would have fixed.
    """
    huge = "x" * 800_000  # ~200k tokens: over gpt-oss-20b's ~131k window
    message = request(user(huge), user("decide"))

    correct, _ = pipeline([trim_to_context(output_reserve=0), guard_request()])
    assert (await correct.complete("persona_turn", message)).text

    reversed_order, _ = pipeline([guard_request(), trim_to_context(output_reserve=0)])
    with pytest.raises(RequestTooLargeError):
        await reversed_order.complete("persona_turn", message)


async def test_reporting_is_position_independent() -> None:
    """The counter-example, documented so nobody "fixes" it.

    `record_shaping` works on the way out, and the shaping middleware annotate
    the context before descending — so it reports the same thing wherever it sits.
    Only `scrub -> trim -> guard` is order-sensitive.
    """
    huge = "x" * 600_000
    message = request(user(huge), user("decide"))

    for order in (
        [trim_to_context(output_reserve=0), record_shaping()],
        [record_shaping(), trim_to_context(output_reserve=0)],
    ):
        pipe, _ = pipeline(order)
        response = await pipe.complete("persona_turn", message)
        assert int(cast(int, response.metadata["dropped_messages"])) >= 1


async def test_scrubbing_first_keeps_the_secret_out_of_the_cache_key() -> None:
    """Scrub after trim and the key is computed over text that was never sent."""
    store = InMemoryCacheStore()
    router, _ = build_router({}, llm_mode="live")
    router._cache = ResponseCache("live", store)
    pipe = LLMPipeline(router, [scrub_secrets(), trim_to_context()])

    message = request(user(f"deploy {SECRET}"))
    await pipe.complete("persona_turn", message)

    scrubbed = request(user(f"deploy {redact(f'deploy {SECRET}')[0].split('deploy ')[1]}"))
    spec = router.candidates("persona_turn")[0]
    assert cache_key(spec, scrubbed) in store.entries, "the key must match the scrubbed prompt"


# ----------------------------------------------------------------- the defaults


async def test_the_default_pipeline_handles_a_hostile_request() -> None:
    """Secrets, oversized context and reporting, in one call."""
    pipe, models = pipeline(None)
    response = await pipe.complete(
        "persona_turn",
        request(ChatMessage(role="system", content=f"key={SECRET}"), user("q" * 900_000)),
    )

    sent = models["openai/gpt-oss-20b"].last_messages
    assert SECRET not in "".join(m.content for m in sent)
    assert response.metadata["redactions"] == 1
    assert response.metadata["truncated"] is True


async def test_the_pipeline_exposes_the_router_and_an_estimate() -> None:
    pipe, _ = pipeline([])
    assert pipe.router.candidates("persona_turn")[0].name == "openai/gpt-oss-20b"
    assert pipe.estimated_tokens("persona_turn", request(user("x" * 400))) > 100


async def test_an_empty_chain_is_a_plain_router_call() -> None:
    pipe, models = pipeline([])
    response = await pipe.complete("persona_turn", request(user("hello")))
    assert response.text and models["openai/gpt-oss-20b"].calls == 1


def test_the_default_chain_is_ordered_by_name() -> None:
    """Named closures, so the order is assertable rather than just its length."""
    pipe, _ = pipeline(None)
    assert pipe.middleware_names == (
        "scrub_secrets",
        "trim_to_context",
        "guard_request",
        "record_shaping",
    )


def test_the_router_is_reachable_but_documented_as_not_for_calls() -> None:
    assert LLMPipeline.router.__doc__ and "not to make calls" in LLMPipeline.router.__doc__
