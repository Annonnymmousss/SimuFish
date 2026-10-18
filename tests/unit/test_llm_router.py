"""The router: candidates, breakers, retries, failover, and the route audit trail."""

from __future__ import annotations

import random
from typing import Any, cast
from uuid import uuid4

import pytest
from app.core.config import Settings
from app.llm.base import ChatMessage, ChatRequest
from app.llm.breaker import BreakerRegistry
from app.llm.budget import BudgetGuard, call_context
from app.llm.cache import InMemoryCacheStore, ResponseCache
from app.llm.errors import (
    AllCandidatesFailedError,
    BudgetExhaustedError,
    CacheMissError,
)
from app.llm.ledger import CostRollup, InMemoryLedger
from app.llm.limits import InMemoryDailyCounters, RateLimiter
from app.llm.pool import ProviderPool
from app.llm.providers import ModelBuilder
from app.llm.registry import ModelRegistry, Provider
from app.llm.retry import RetryPolicy
from app.llm.router import ModelRouter
from langchain_core.messages import AIMessage
from structlog.testing import capture_logs

REQUEST = ChatRequest(messages=(ChatMessage(role="user", content="why did you churn?"),))
FAST_RETRIES = RetryPolicy(max_attempts=3, base_delay_s=0.0, max_delay_s=0.0)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

    async def sleep(self, seconds: float) -> None:
        self.advance(seconds)


class ScriptedModel:
    """Returns (or raises) one scripted item per call, repeating the last forever."""

    def __init__(self, model: str, script: list[Any]) -> None:
        self.model = model
        self.script = script
        self.calls = 0
        self.last_messages: list[Any] = []

    async def ainvoke(self, messages: list[Any], **_: Any) -> Any:
        item = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        self.last_messages = list(messages)
        if isinstance(item, Exception):
            raise item
        return item


def build_router(
    scripts: dict[str, list[Any]],
    *,
    clock: FakeClock | None = None,
    **settings_overrides: Any,
) -> tuple[ModelRouter, dict[str, ScriptedModel]]:
    clock = clock or FakeClock()
    models: dict[str, ScriptedModel] = {}

    def builder(spec: Any, *_: Any) -> Any:
        # One stub per model name. The provider rebuilds its client per sampling
        # combination, and a fresh stub each time would silently restart the
        # script — which is exactly the bug this once hid.
        if spec.name not in models:
            models[spec.name] = ScriptedModel(
                spec.name, scripts.get(spec.name, [AIMessage(content="ok")])
            )
        return models[spec.name]

    settings = Settings(
        **{"google_api_key": "g", "groq_api_key": "k", "llm_failover": True, **settings_overrides}
    )
    builders: dict[Provider, ModelBuilder] = {
        provider: cast(ModelBuilder, builder) for provider in ("google", "groq", "ollama")
    }
    pool = ProviderPool(settings, registry=ModelRegistry(), builders=builders)
    router = ModelRouter(
        settings,
        pool,
        limiter=RateLimiter(counters=InMemoryDailyCounters(), clock=clock, sleep=clock.sleep),
        breakers=BreakerRegistry(failure_threshold=2, cooldown_s=30, clock=clock),
        policy=FAST_RETRIES,
        rng=random.Random(0),
    )
    return router, models


# ------------------------------------------------------------------ candidates


def test_candidates_start_with_the_task_model_then_other_providers() -> None:
    router, _ = build_router({})
    chain = [spec.name for spec in router.candidates("persona_turn")]
    assert chain[0] == "openai/gpt-oss-20b"  # the declared model for this task
    assert "gemini-3.5-flash-lite" in chain  # google default as a fallback
    assert chain[-1] == "qwen3:8b"  # local last


def test_failover_can_be_switched_off() -> None:
    router, _ = build_router({}, llm_failover=False)
    assert [spec.name for spec in router.candidates("report")] == ["gemini-3.8-flash"]


def test_an_override_pins_the_chain_to_one_provider() -> None:
    router, _ = build_router({}, llm_provider_override="ollama")
    assert [spec.name for spec in router.candidates("world_build")] == ["qwen3:8b"]


async def test_an_unconfigured_provider_is_skipped_at_call_time_not_filtered_out() -> None:
    """It stays a candidate so its *recordings* remain reachable without keys.

    Filtering the chain by credentials made a response recorded under a fallback
    model unreplayable in CI, where no keys exist — see
    `test_a_recording_made_under_a_fallback_replays_without_any_keys`.
    """
    router, models = build_router(
        {"openai/gpt-oss-20b": [RuntimeError("503 unavailable")]}, google_api_key=None
    )
    chain = [spec.name for spec in router.candidates("persona_turn")]
    assert "gemini-3.5-flash-lite" in chain, "the chain is not pruned by credentials"

    response = await router.complete("persona_turn", REQUEST)
    route = cast(list[dict[str, Any]], response.metadata["route"])

    assert [step["outcome"] for step in route] == [
        "provider_unavailable",
        "provider_not_configured",
        "ok",
    ]
    assert response.model == "qwen3:8b", "it fell through to the one provider that is usable"
    assert "gemini-3.5-flash-lite" not in models, "no client was built for it"


# --------------------------------------------------------------------- routing


async def test_a_successful_call_records_the_route() -> None:
    router, _ = build_router({})
    response = await router.complete("persona_turn", REQUEST)

    assert response.model == "openai/gpt-oss-20b"
    assert response.metadata["task"] == "persona_turn"
    assert response.metadata["priority"] == 10  # persona turns outrank everything
    assert response.metadata["failed_over"] is False
    assert response.metadata["route"] == [
        {
            "model": "openai/gpt-oss-20b",
            "provider": "groq",
            "outcome": "ok",
            "attempts": 1,
            "detail": None,
        }
    ]


async def test_a_retryable_failure_is_retried_on_the_same_model() -> None:
    router, models = build_router(
        {"openai/gpt-oss-20b": [RuntimeError("429 rate limit"), AIMessage(content="second try")]}
    )
    response = await router.complete("persona_turn", REQUEST)

    assert response.text == "second try"
    assert response.metadata["attempts"] == 2
    assert response.metadata["failed_over"] is False
    assert models["openai/gpt-oss-20b"].calls == 2


async def test_exhausted_retries_fail_over_to_the_next_provider() -> None:
    router, _ = build_router({"openai/gpt-oss-20b": [RuntimeError("503 unavailable")]})
    response = await router.complete("persona_turn", REQUEST)

    assert response.provider == "google"
    assert response.metadata["failed_over"] is True
    route = cast(list[dict[str, Any]], response.metadata["route"])
    assert [step["outcome"] for step in route] == ["provider_unavailable", "ok"]
    assert route[0]["attempts"] == FAST_RETRIES.max_attempts


async def test_an_auth_failure_fails_over_without_retrying() -> None:
    router, models = build_router({"openai/gpt-oss-20b": [RuntimeError("401 invalid api key")]})
    response = await router.complete("persona_turn", REQUEST)

    assert response.provider == "google"
    assert models["openai/gpt-oss-20b"].calls == 1, "an auth failure must not be retried"


async def test_blocked_content_fails_over_but_is_not_retried() -> None:
    """Another provider may well answer a prompt that one provider's filter refused."""
    router, models = build_router(
        {"openai/gpt-oss-20b": [RuntimeError("blocked by safety settings")]}
    )
    response = await router.complete("persona_turn", REQUEST)
    assert response.provider == "google"
    assert models["openai/gpt-oss-20b"].calls == 1


async def test_a_daily_quota_exhaustion_fails_over_immediately() -> None:
    """20 requests a day on the flagship is the real constraint this must survive."""
    router, _ = build_router({})
    flagship = router.limiter.for_spec(router._pool.registry.get("gemini-3.8-flash"))
    for _ in range(20):
        await flagship.acquire(priority=99, cost=1)

    response = await router.complete("report", REQUEST)
    route = cast(list[dict[str, Any]], response.metadata["route"])
    assert route[0]["outcome"] == "daily_quota_exhausted"
    assert response.model != "gemini-3.8-flash"


async def test_an_open_circuit_is_skipped_without_a_call() -> None:
    router, models = build_router({"openai/gpt-oss-20b": [RuntimeError("503 unavailable")]})
    await router.complete("persona_turn", REQUEST)  # trips the groq circuit
    calls_after_first = models["openai/gpt-oss-20b"].calls

    response = await router.complete("persona_turn", REQUEST)
    route = cast(list[dict[str, Any]], response.metadata["route"])

    assert route[0]["outcome"] == "skipped_circuit_open"
    assert "circuit open" in (route[0]["detail"] or "")
    assert models["openai/gpt-oss-20b"].calls == calls_after_first, "no call on an open circuit"


async def test_the_circuit_closes_again_after_a_successful_probe() -> None:
    clock = FakeClock()
    router, _ = build_router(
        {
            "openai/gpt-oss-20b": [RuntimeError("503 unavailable")] * FAST_RETRIES.max_attempts
            + [AIMessage(content="back")]
        },
        clock=clock,
    )
    await router.complete("persona_turn", REQUEST)  # opens the circuit
    clock.advance(600)  # cooldown elapses -> half open

    response = await router.complete("persona_turn", REQUEST)
    assert response.text == "back"
    assert response.provider == "groq"
    assert router.breakers.model("openai/gpt-oss-20b").state == "closed"


async def test_when_everything_fails_the_error_carries_the_whole_route() -> None:
    router, _ = build_router(
        {
            "openai/gpt-oss-20b": [RuntimeError("503 unavailable")],
            "gemini-3.5-flash-lite": [RuntimeError("500 internal")],
            "qwen3:8b": [RuntimeError("connection refused")],
        }
    )
    with pytest.raises(AllCandidatesFailedError) as caught:
        await router.complete("persona_turn", REQUEST)

    route = cast(list[dict[str, Any]], caught.value.details["route"])
    assert [step["model"] for step in route] == [
        "openai/gpt-oss-20b",
        "gemini-3.5-flash-lite",
        "qwen3:8b",
    ]
    assert caught.value.retryable is False
    assert "No model could serve" in caught.value.message


async def test_usage_is_reconciled_against_the_token_estimate() -> None:
    """The TPM bucket is charged an estimate up front, then corrected."""
    router, _ = build_router(
        {
            "openai/gpt-oss-20b": [
                AIMessage(
                    content="ok",
                    usage_metadata={"input_tokens": 5, "output_tokens": 5, "total_tokens": 10},
                )
            ]
        }
    )
    response = await router.complete("persona_turn", REQUEST)
    limiter = router.limiter.for_spec(router._pool.registry.get("openai/gpt-oss-20b"))
    # Estimate assumed 800 output tokens; actual was 10, so the bucket got credit back.
    assert response.usage.total_tokens == 10
    assert await limiter.remaining_today() == 999


async def test_priority_can_be_overridden_per_call() -> None:
    router, _ = build_router({})
    response = await router.complete("report", REQUEST, priority=1)
    assert response.metadata["priority"] == 1


# ----------------------------------------------------------------- replay cache


def build_cached_router(
    scripts: dict[str, Any], *, mode: str = "cache_first", store: InMemoryCacheStore | None = None
) -> tuple[ModelRouter, dict[str, ScriptedModel], InMemoryCacheStore]:
    store = store or InMemoryCacheStore()
    router, models = build_router(scripts, llm_mode=mode)
    router._cache = ResponseCache(mode, store)  # type: ignore[arg-type]
    return router, models, store


async def test_a_recorded_response_is_replayed_without_calling_the_provider() -> None:
    router, models, store = build_cached_router({"openai/gpt-oss-20b": [AIMessage(content="live")]})

    first = await router.complete("persona_turn", REQUEST)
    assert first.text == "live"
    assert models["openai/gpt-oss-20b"].calls == 1
    assert len(store.entries) == 1

    second = await router.complete("persona_turn", REQUEST)
    assert second.text == "live"
    assert second.metadata["cache_hit"] is True
    assert second.metadata["attempts"] == 0
    assert models["openai/gpt-oss-20b"].calls == 1, "a hit must not reach the provider"


async def test_a_cache_hit_spends_no_quota_and_cannot_trip_a_breaker() -> None:
    """The whole point of checking the cache above admission control."""
    router, _, _ = build_cached_router({"openai/gpt-oss-20b": [AIMessage(content="ok")]})
    limiter = router.limiter.for_spec(router._pool.registry.get("openai/gpt-oss-20b"))

    await router.complete("persona_turn", REQUEST)
    spent_after_live_call = await limiter.remaining_today()

    for _ in range(50):
        await router.complete("persona_turn", REQUEST)

    assert await limiter.remaining_today() == spent_after_live_call
    assert router.breakers.model("openai/gpt-oss-20b").state == "closed"


async def test_replay_only_never_calls_a_provider_and_names_the_fix() -> None:
    router, models, _ = build_cached_router(
        {"openai/gpt-oss-20b": [AIMessage(content="never")]}, mode="replay_only"
    )
    with pytest.raises(CacheMissError, match="make record") as caught:
        await router.complete("persona_turn", REQUEST)

    # The error names the model the caller asked for, not the last fallback checked.
    assert caught.value.model == "openai/gpt-oss-20b"
    route = cast(list[dict[str, Any]], caught.value.details["route"])
    assert [step["outcome"] for step in route] == ["cache_miss"] * 3
    assert all(model.calls == 0 for model in models.values()), "replay_only reached a provider"


async def test_replay_only_finds_a_recording_made_against_a_fallback_model() -> None:
    """A run that failed over must still replay: the recording is under the model that served it."""
    store = InMemoryCacheStore()
    live_router, _, _ = build_cached_router(
        {"openai/gpt-oss-20b": [RuntimeError("503 unavailable")]}, store=store
    )
    recorded = await live_router.complete("persona_turn", REQUEST)
    assert recorded.provider == "google"

    replay_router, models, _ = build_cached_router({}, mode="replay_only", store=store)
    replayed = await replay_router.complete("persona_turn", REQUEST)

    assert replayed.provider == "google"
    assert replayed.metadata["cache_hit"] is True
    route = cast(list[dict[str, Any]], replayed.metadata["route"])
    assert [step["outcome"] for step in route] == ["cache_miss", "cache_hit"]
    assert all(model.calls == 0 for model in models.values())


async def test_live_mode_records_without_ever_replaying() -> None:
    router, models, store = build_cached_router(
        {"openai/gpt-oss-20b": [AIMessage(content="one"), AIMessage(content="two")]}, mode="live"
    )
    assert (await router.complete("persona_turn", REQUEST)).text == "one"
    assert (await router.complete("persona_turn", REQUEST)).text == "two"
    assert models["openai/gpt-oss-20b"].calls == 2
    assert len(store.entries) == 1, "the second call re-recorded the same key"


async def test_a_failed_call_is_not_recorded() -> None:
    router, _, store = build_cached_router(
        {
            "openai/gpt-oss-20b": [RuntimeError("503 unavailable")],
            "gemini-3.5-flash-lite": [RuntimeError("500 internal")],
            "qwen3:8b": [RuntimeError("connection refused")],
        }
    )
    with pytest.raises(AllCandidatesFailedError):
        await router.complete("persona_turn", REQUEST)
    assert store.entries == {}


# ------------------------------------------------------------ ledger & budget


def build_metered_router(
    scripts: dict[str, Any], *, ceiling: int = 500_000, store: InMemoryCacheStore | None = None
) -> tuple[ModelRouter, dict[str, ScriptedModel], InMemoryLedger]:
    ledger = InMemoryLedger()
    # The ceiling is applied to the guard directly: Settings floors it at 1k, and
    # these tests want tiny budgets.
    router, models = build_router(scripts, llm_mode="live")
    router._cache = ResponseCache("cache_first", store or InMemoryCacheStore())
    router._ledger = ledger
    router._budget = BudgetGuard(ledger, ceiling=ceiling)
    return router, models, ledger


async def test_every_call_writes_one_ledger_row() -> None:
    run = uuid4()
    router, _, ledger = build_metered_router(
        {
            "openai/gpt-oss-20b": [
                AIMessage(
                    content="price rose",
                    usage_metadata={"input_tokens": 90, "output_tokens": 30, "total_tokens": 120},
                )
            ]
        }
    )

    with call_context(run_id=run, agent_id="customer_2"):
        await router.complete("persona_turn", REQUEST)

    entries = await ledger.entries_for_run(run)
    assert len(entries) == 1
    recorded = entries[0]
    assert recorded.task == "persona_turn"
    assert (recorded.model, recorded.outcome) == ("openai/gpt-oss-20b", "ok")
    assert (recorded.input_tokens, recorded.output_tokens) == (90, 30)
    assert recorded.agent_id == "customer_2"
    assert recorded.cost_usd > 0


async def test_a_replay_is_ledgered_as_free() -> None:
    run = uuid4()
    router, _, ledger = build_metered_router({"openai/gpt-oss-20b": [AIMessage(content="ok")]})

    with call_context(run_id=run):
        await router.complete("persona_turn", REQUEST)  # live
        await router.complete("persona_turn", REQUEST)  # replay

    rollup = CostRollup.of(await ledger.entries_for_run(run))
    assert rollup.calls == 2
    assert rollup.cache_hits == 1
    assert rollup.cache_hit_rate == 0.5
    assert rollup.billable_tokens < rollup.total_tokens


async def test_a_terminal_failure_is_ledgered_with_its_outcome() -> None:
    run = uuid4()
    router, _, ledger = build_metered_router(
        {
            "openai/gpt-oss-20b": [RuntimeError("503 unavailable")],
            "gemini-3.5-flash-lite": [RuntimeError("500 internal")],
            "qwen3:8b": [RuntimeError("connection refused")],
        }
    )

    with call_context(run_id=run), pytest.raises(AllCandidatesFailedError):
        await router.complete("persona_turn", REQUEST)

    entries = await ledger.entries_for_run(run)
    assert [entry.outcome for entry in entries] == ["all_candidates_failed"]
    assert entries[0].attempts == FAST_RETRIES.max_attempts * 3


async def test_an_exhausted_budget_refuses_before_reaching_a_provider() -> None:
    run = uuid4()
    router, models, _ = build_metered_router(
        {"openai/gpt-oss-20b": [AIMessage(content="ok")]}, ceiling=1_000
    )
    await router.budget.record(run, 1_000)

    with call_context(run_id=run), pytest.raises(BudgetExhaustedError) as caught:
        await router.complete("persona_turn", REQUEST)

    assert all(m.calls == 0 for m in models.values()), "spent budget still called a provider"
    assert caught.value.ceiling == 1_000


async def test_an_exhausted_budget_does_not_fail_over() -> None:
    """Failing over would spend another provider's capacity on a budget already gone."""
    run = uuid4()
    router, models, _ = build_metered_router(
        {"openai/gpt-oss-20b": [AIMessage(content="ok")]}, ceiling=10
    )
    await router.budget.record(run, 10)

    with call_context(run_id=run), pytest.raises(BudgetExhaustedError):
        await router.complete("persona_turn", REQUEST)

    assert sum(model.calls for model in models.values()) == 0


async def test_a_spent_budget_can_still_be_replayed() -> None:
    """Replays are free, so a run out of budget stays reproducible."""
    run = uuid4()
    store = InMemoryCacheStore()
    router, _, _ = build_metered_router(
        {"openai/gpt-oss-20b": [AIMessage(content="recorded")]}, store=store
    )
    with call_context(run_id=run):
        await router.complete("persona_turn", REQUEST)

    await router.budget.record(run, router.budget.ceiling)
    with call_context(run_id=run):
        replayed = await router.complete("persona_turn", REQUEST)

    assert replayed.text == "recorded"
    assert replayed.metadata["cache_hit"] is True


async def test_calls_outside_a_run_are_ledgered_but_unbudgeted() -> None:
    router, _, ledger = build_metered_router(
        {"gemini-3.8-flash": [AIMessage(content="world")]}, ceiling=1
    )
    await router.complete("world_build", REQUEST)  # no call_context

    assert len(ledger.entries) == 1
    assert ledger.entries[0].run_id is None


async def test_the_prompt_version_is_recorded_on_the_ledger_row() -> None:
    """A cost or quality regression must be traceable to a specific prompt edit."""
    run = uuid4()
    router, _, ledger = build_metered_router({"openai/gpt-oss-20b": [AIMessage(content="ok")]})
    request = ChatRequest(messages=REQUEST.messages, prompt_version="persona.turn@abc123def456")

    with call_context(run_id=run):
        await router.complete("persona_turn", request)  # live
        await router.complete("persona_turn", request)  # replay

    entries = await ledger.entries_for_run(run)
    assert [entry.prompt_version for entry in entries] == ["persona.turn@abc123def456"] * 2

    rollup = CostRollup.of(entries)
    assert rollup.by_prompt_version == {
        "persona.turn@abc123def456": sum(entry.total_tokens for entry in entries)
    }


async def test_a_failed_call_still_records_which_prompt_asked_for_it() -> None:
    run = uuid4()
    router, _, ledger = build_metered_router(
        {
            "openai/gpt-oss-20b": [RuntimeError("503 unavailable")],
            "gemini-3.5-flash-lite": [RuntimeError("500 internal")],
            "qwen3:8b": [RuntimeError("connection refused")],
        }
    )
    request = ChatRequest(messages=REQUEST.messages, prompt_version="persona.turn@deadbeef")

    with call_context(run_id=run), pytest.raises(AllCandidatesFailedError):
        await router.complete("persona_turn", request)

    entries = await ledger.entries_for_run(run)
    assert entries[0].prompt_version == "persona.turn@deadbeef"


async def test_calls_without_a_prompt_template_record_no_version() -> None:
    router, _, ledger = build_metered_router({"openai/gpt-oss-20b": [AIMessage(content="ok")]})
    await router.complete("persona_turn", REQUEST)
    assert ledger.entries[0].prompt_version is None
    assert CostRollup.of(ledger.entries).by_prompt_version == {}


async def test_a_call_without_a_prompt_template_is_logged_as_unattributed() -> None:
    """None stays representable, but it must never be silent."""
    router, _, _ = build_metered_router({"openai/gpt-oss-20b": [AIMessage(content="ok")]})

    with capture_logs() as logs:
        await router.complete("persona_turn", REQUEST)  # no prompt_version

    warnings = [entry for entry in logs if entry["event"] == "llm.unattributed_call"]
    assert warnings and warnings[0]["task"] == "persona_turn"


async def test_an_attributed_call_logs_no_warning() -> None:
    router, _, _ = build_metered_router({"openai/gpt-oss-20b": [AIMessage(content="ok")]})
    request = ChatRequest(messages=REQUEST.messages, prompt_version="persona.turn@abc123")

    with capture_logs() as logs:
        await router.complete("persona_turn", request)

    assert not [entry for entry in logs if entry["event"] == "llm.unattributed_call"]


async def test_a_recording_made_under_a_fallback_replays_without_any_keys() -> None:
    """The CI failure this fix exists for.

    Recording live, the preferred model hit its rate limit and the call failed
    over, so the recording was keyed to the *fallback* model. CI then replayed
    with no credentials at all — and because the chain used to be pruned by
    credentials, the fallback was no longer a candidate and its own recording
    became unreachable. A replay contacts nobody, so credentials must not decide
    which recordings are visible.
    """
    store = InMemoryCacheStore()

    # Record: the preferred model is unavailable, so Gemini serves and is recorded.
    recorder, _, _ = build_cached_router(
        {"openai/gpt-oss-20b": [RuntimeError("503 unavailable")]}, store=store
    )
    recorded = await recorder.complete("persona_turn", REQUEST)
    assert recorded.provider == "google"

    # Replay in a keyless environment, as CI does.
    keyless, models = build_router({}, google_api_key=None, groq_api_key=None)
    keyless._cache = ResponseCache("replay_only", store)
    replayed = await keyless.complete("persona_turn", REQUEST)

    assert replayed.metadata["cache_hit"] is True
    assert replayed.provider == "google"
    assert all(model.calls == 0 for model in models.values()), "replay_only called a provider"
