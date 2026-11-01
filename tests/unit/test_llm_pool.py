"""Task -> provider routing, lazily and with one env var able to move everything."""

from __future__ import annotations

from typing import Any

import pytest
from app.core.config import Settings
from app.llm.errors import ModelNotAvailableError, ProviderNotConfiguredError
from app.llm.pool import ProviderPool
from app.llm.registry import TASK_MODELS, Provider
from langchain_core.messages import AIMessage


class StubModel:
    async def ainvoke(self, messages: list[Any], **_: Any) -> Any:
        return AIMessage(content="ok")


def pool_for(**overrides: Any) -> tuple[ProviderPool, list[str]]:
    built: list[str] = []

    def builder(spec: Any, *_: Any) -> Any:
        built.append(spec.name)
        return StubModel()

    settings = Settings(**{"google_api_key": "g", "groq_api_key": "k", **overrides})
    builders: dict[Provider, Any] = dict.fromkeys(("google", "groq", "ollama"), builder)
    return ProviderPool(settings, builders=builders), built


def test_tasks_route_to_their_declared_models() -> None:
    pool, _ = pool_for()
    assert pool.for_task("world_build").spec.name == TASK_MODELS["world_build"]
    assert pool.for_task("persona_turn").spec.provider == "groq"


def test_providers_are_built_once_and_reused() -> None:
    pool, built = pool_for()
    pool.for_task("world_build")
    pool.for_task("report")  # same model as world_build
    assert built == []  # nothing is built until a call actually needs a client
    assert pool.for_task("world_build") is pool.for_task("report")


def test_override_moves_every_task_to_one_provider() -> None:
    pool, _ = pool_for(llm_provider_override="ollama")
    assert pool.override == "ollama"
    assert {pool.for_task(task).spec.provider for task in TASK_MODELS} == {"ollama"}


def test_override_keeps_a_task_already_on_that_provider() -> None:
    pool, _ = pool_for(llm_provider_override="groq")
    assert pool.for_task("persona_turn").spec.name == TASK_MODELS["persona_turn"]


def test_default_model_follows_the_override() -> None:
    pool, _ = pool_for(default_model="gemini-3.8-flash", llm_provider_override="ollama")
    assert pool.default().spec.provider == "ollama"


def test_configured_providers_reflect_available_credentials() -> None:
    assert ProviderPool(Settings(google_api_key="g", groq_api_key="k")).configured_providers() == [
        "google",
        "groq",
        "ollama",
    ]
    # Ollama is local, so it is always available.
    keyless = ProviderPool(Settings(google_api_key=None, groq_api_key=None))
    assert keyless.configured_providers() == ["ollama"]


def test_unroutable_tasks_are_reported_rather_than_crashing_startup() -> None:
    pool = ProviderPool(Settings(google_api_key=None, groq_api_key="k"))
    assert set(pool.unroutable_tasks()) == {
        "world_build",
        "importance",
        "reconcile",
        "reflection",
        "report",
        "judge",
    }
    assert ProviderPool(Settings(google_api_key="g", groq_api_key="k")).unroutable_tasks() == []
    # ...and an override onto a local provider makes everything routable again.
    local_only = ProviderPool(
        Settings(google_api_key=None, groq_api_key=None, llm_provider_override="ollama")
    )
    assert local_only.unroutable_tasks() == []


def test_requesting_a_task_without_credentials_raises_the_typed_error() -> None:
    pool, _ = pool_for(google_api_key=None)
    with pytest.raises(ProviderNotConfiguredError, match="SIMUFISH_GOOGLE_API_KEY"):
        pool.for_task("world_build")


def test_unknown_model_raises() -> None:
    pool, _ = pool_for()
    with pytest.raises(ModelNotAvailableError):
        pool.provider("gpt-4o")


def test_warm_validates_policy_at_startup() -> None:
    pool, _ = pool_for()
    assert pool.warm() > 0
