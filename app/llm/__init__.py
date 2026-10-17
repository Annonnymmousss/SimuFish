"""LLM access: model registry, provider adapters, router, cache (Phase 1).

RULE: may import `app.infra`, `app.core`, `app.domain`. Nothing above may be
imported here.

Phase 1.1: the registry (capabilities, free-tier limits, list prices), one
adapter per provider behind a single `ChatProvider` contract, task -> model
policy, and a one-env-var provider override.

Phase 1.2: `ModelRouter` is the entry point everything above this layer uses. It
applies priority admission control (RPM/TPM buckets plus a persisted RPD
counter), full-jitter retries, two-tier circuit breakers and provider failover,
and records the route taken on every response. The replay cache (1.3), token
ledger (1.4) and tracing (1.5) wrap the router without changing it.
"""

from app.llm.base import ChatMessage, ChatProvider, ChatRequest, ChatResponse, Sampling, Usage
from app.llm.breaker import BreakerRegistry, CircuitBreaker
from app.llm.errors import (
    AllCandidatesFailedError,
    ContentBlockedError,
    DailyQuotaExhaustedError,
    LLMError,
    MalformedResponseError,
    ModelNotAvailableError,
    ProviderAuthError,
    ProviderNotConfiguredError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitedError,
)
from app.llm.limits import RateLimiter, estimate_tokens
from app.llm.pool import ProviderPool
from app.llm.registry import MODEL_SPECS, TASK_MODELS, ModelRegistry, ModelSpec, Provider, Task
from app.llm.retry import RetryPolicy, with_retries
from app.llm.router import ModelRouter, RouteStep

__all__ = [
    "MODEL_SPECS",
    "TASK_MODELS",
    "AllCandidatesFailedError",
    "BreakerRegistry",
    "ChatMessage",
    "ChatProvider",
    "ChatRequest",
    "ChatResponse",
    "CircuitBreaker",
    "ContentBlockedError",
    "DailyQuotaExhaustedError",
    "LLMError",
    "MalformedResponseError",
    "ModelNotAvailableError",
    "ModelRegistry",
    "ModelRouter",
    "ModelSpec",
    "Provider",
    "ProviderAuthError",
    "ProviderNotConfiguredError",
    "ProviderPool",
    "ProviderTimeoutError",
    "ProviderUnavailableError",
    "RateLimitedError",
    "RateLimiter",
    "RetryPolicy",
    "RouteStep",
    "Sampling",
    "Task",
    "Usage",
    "estimate_tokens",
    "with_retries",
]
