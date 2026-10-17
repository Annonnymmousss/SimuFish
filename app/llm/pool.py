"""Resolves tasks to ready-to-call providers.

Lazy and cached: a client is built the first time a model is actually used, so an
unconfigured provider costs nothing until something asks for it.
"""

from __future__ import annotations

from app.core.config import Settings
from app.core.logging import get_logger
from app.llm.base import ChatProvider
from app.llm.providers import BUILDERS, LangChainChatProvider, ModelBuilder, is_configured
from app.llm.registry import PROVIDER_DEFAULTS, TASK_MODELS, ModelRegistry, Provider, Task

_log = get_logger("app.llm.pool")


class ProviderPool:
    def __init__(
        self,
        settings: Settings,
        *,
        registry: ModelRegistry | None = None,
        builders: dict[Provider, ModelBuilder] | None = None,
    ) -> None:
        self._settings = settings
        self._registry = registry or ModelRegistry()
        self._builders = builders or BUILDERS
        self._providers: dict[str, ChatProvider] = {}

    @property
    def registry(self) -> ModelRegistry:
        return self._registry

    @property
    def override(self) -> Provider | None:
        """One env var (SIMUFISH_LLM_PROVIDER_OVERRIDE) moves the whole app."""
        return self._settings.llm_provider_override

    def configured_providers(self) -> list[Provider]:
        return [p for p in PROVIDER_DEFAULTS if is_configured(p, self._settings)]

    def unroutable_tasks(self) -> list[Task]:
        """Tasks whose provider has no credentials — surfaced by /readyz."""
        return [
            task
            for task in TASK_MODELS
            if not is_configured(
                self._registry.resolve(task, override=self.override).provider, self._settings
            )
        ]

    def provider(self, model_name: str) -> ChatProvider:
        """An explicit model, ignoring the override — the caller asked by name."""
        if model_name not in self._providers:
            spec = self._registry.get(model_name)
            self._providers[model_name] = LangChainChatProvider(
                spec, self._settings, self._builders[spec.provider]
            )
            _log.debug("llm.provider_created", model=spec.name, provider=spec.provider)
        return self._providers[model_name]

    def for_task(self, task: Task) -> ChatProvider:
        return self.provider(self._registry.resolve(task, override=self.override).name)

    def default(self) -> ChatProvider:
        spec = self._registry.get(self._settings.default_model)
        if self.override and spec.provider != self.override:
            spec = self._registry.get(PROVIDER_DEFAULTS[self.override])
        return self.provider(spec.name)

    def warm(self) -> int:
        """Validate the registry and policy maps at startup. Returns the model count."""
        return self._registry.warm()
