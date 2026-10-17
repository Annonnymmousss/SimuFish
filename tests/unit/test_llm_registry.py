"""The registry is the single source of truth for models, limits and policy."""

from __future__ import annotations

import pytest
from app.llm.errors import ModelNotAvailableError
from app.llm.registry import (
    MODEL_SPECS,
    PROVIDER_DEFAULTS,
    TASK_MODELS,
    ModelRegistry,
    ModelSpec,
)


def test_warm_validates_both_policy_maps() -> None:
    assert ModelRegistry().warm() == len(MODEL_SPECS)


def test_every_task_maps_to_a_declared_model() -> None:
    registry = ModelRegistry()
    for task in TASK_MODELS:
        assert registry.for_task(task).name == TASK_MODELS[task]


def test_judge_comes_from_a_different_family_than_persona_turns() -> None:
    """An LLM judge must not grade its own family's output (PRD 13)."""
    registry = ModelRegistry()
    assert registry.for_task("judge").family != registry.for_task("persona_turn").family


def test_warm_rejects_a_judge_from_the_generator_family() -> None:
    specs = dict(MODEL_SPECS)
    registry = ModelRegistry(specs)
    original = TASK_MODELS["judge"]
    TASK_MODELS["judge"] = TASK_MODELS["persona_turn"]
    try:
        with pytest.raises(ValueError, match="different family"):
            registry.warm()
    finally:
        TASK_MODELS["judge"] = original


def test_warm_rejects_unknown_models_in_the_provider_defaults() -> None:
    partial = {k: v for k, v in MODEL_SPECS.items() if v.provider != "ollama"}
    with pytest.raises(ValueError, match="defaults to unknown model"):
        ModelRegistry(partial).warm()


def test_unknown_model_raises_a_typed_llm_error() -> None:
    with pytest.raises(ModelNotAvailableError):
        ModelRegistry().get("gpt-4o")


def test_resolve_honours_a_provider_override() -> None:
    registry = ModelRegistry()
    assert registry.resolve("world_build").provider == "google"
    assert registry.resolve("world_build", override="ollama").name == PROVIDER_DEFAULTS["ollama"]
    # A task already on the overridden provider keeps its own (better) model.
    assert registry.resolve("persona_turn", override="groq").name == TASK_MODELS["persona_turn"]


def test_every_provider_has_a_default_model_of_its_own() -> None:
    registry = ModelRegistry()
    for provider, model in PROVIDER_DEFAULTS.items():
        assert registry.get(model).provider == provider
        assert registry.by_provider(provider)


def test_persona_turns_run_on_a_model_that_honours_temperature() -> None:
    """Phase 9 gives each persona its own temperature; a fixed-sampling model cannot."""
    assert ModelRegistry().for_task("persona_turn").supports_temperature is True


def test_hosted_free_tier_models_declare_their_limits() -> None:
    """Phase 1.2's token buckets are built from these numbers."""
    for spec in MODEL_SPECS.values():
        if spec.provider != "ollama":
            assert spec.rpm and spec.rpd, f"{spec.name} is missing free-tier limits"
            assert spec.price_per_1k_input > 0 and spec.price_per_1k_output > 0


def test_spec_rejects_a_free_tier_model_without_limits() -> None:
    with pytest.raises(ValueError, match="must declare rpm and rpd"):
        ModelSpec(
            name="broken",
            provider="google",
            family="gemini",
            context_tokens=1000,
            supports_tools=False,
            supports_structured_output=False,
        )


def test_spec_rejects_a_nonsense_context_window() -> None:
    with pytest.raises(ValueError, match="context_tokens"):
        ModelSpec(
            name="broken",
            provider="ollama",
            family="qwen",
            context_tokens=0,
            supports_tools=False,
            supports_structured_output=False,
        )


def test_notional_cost_is_reported_per_thousand_tokens() -> None:
    spec = MODEL_SPECS["gemini-3.5-flash-lite"]
    # 10k in / 2k out = 10 * 0.0003 + 2 * 0.0025
    assert spec.notional_cost_usd(10_000, 2_000) == pytest.approx(0.008)
    assert MODEL_SPECS["qwen3:8b"].notional_cost_usd(10_000, 2_000) == 0.0
