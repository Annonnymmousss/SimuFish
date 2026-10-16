"""The model registry is validated at startup, so its failure modes are tested."""

from __future__ import annotations

import pytest
from app.llm.registry import MODEL_SPECS, TASK_MODELS, ModelRegistry, ModelSpec


def test_warm_returns_model_count() -> None:
    assert ModelRegistry().warm() == len(MODEL_SPECS)


def test_every_task_maps_to_a_declared_model() -> None:
    registry = ModelRegistry()
    for task in TASK_MODELS:
        assert registry.for_task(task).name == TASK_MODELS[task]


def test_warm_rejects_a_task_pointing_at_an_unknown_model() -> None:
    partial = {k: v for k, v in MODEL_SPECS.items() if v.provider != "groq"}
    with pytest.raises(ValueError, match="unknown model"):
        ModelRegistry(partial).warm()


def test_unknown_model_lookup_raises() -> None:
    with pytest.raises(ValueError, match="unknown model"):
        ModelRegistry().get("gpt-4o")


def test_spec_rejects_nonsense_context_window() -> None:
    with pytest.raises(ValueError, match="context_tokens"):
        ModelSpec(
            name="broken",
            provider="ollama",
            context_tokens=0,
            supports_tools=False,
            supports_structured_output=False,
        )


def test_free_tier_limits_are_declared_for_hosted_models() -> None:
    """Phase 1's token buckets depend on these being present."""
    for spec in MODEL_SPECS.values():
        if spec.provider in ("google", "groq"):
            assert spec.rpm and spec.rpd, f"{spec.name} is missing free-tier limits"
