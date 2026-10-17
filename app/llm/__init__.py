"""LLM access: model registry, provider adapters, router, cache (Phase 1).

RULE: may import `app.infra`, `app.core`, `app.domain`. Nothing above may be
imported here.

Phase 1.1 ships the registry (capabilities, free-tier limits, list prices), one
adapter per provider behind a single `ChatProvider` contract, task -> model
policy, and a one-env-var provider override. Rate limiting, retries, breakers
(1.2), the replay cache (1.3), the token ledger (1.4) and tracing (1.5) wrap this
layer without changing it.
"""

from app.llm.base import ChatMessage, ChatProvider, ChatRequest, ChatResponse, Sampling, Usage
from app.llm.errors import (
    ContentBlockedError,
    LLMError,
    MalformedResponseError,
    ModelNotAvailableError,
    ProviderAuthError,
    ProviderNotConfiguredError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitedError,
)
from app.llm.pool import ProviderPool
from app.llm.registry import MODEL_SPECS, TASK_MODELS, ModelRegistry, ModelSpec, Provider, Task

__all__ = [
    "MODEL_SPECS",
    "TASK_MODELS",
    "ChatMessage",
    "ChatProvider",
    "ChatRequest",
    "ChatResponse",
    "ContentBlockedError",
    "LLMError",
    "MalformedResponseError",
    "ModelNotAvailableError",
    "ModelRegistry",
    "ModelSpec",
    "Provider",
    "ProviderAuthError",
    "ProviderNotConfiguredError",
    "ProviderPool",
    "ProviderTimeoutError",
    "ProviderUnavailableError",
    "RateLimitedError",
    "Sampling",
    "Task",
    "Usage",
]
