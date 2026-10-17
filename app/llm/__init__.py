"""LLM access: model registry, provider adapters, router, cache (Phase 1).

RULE: may import `app.infra`, `app.core`, `app.domain`. Nothing above may be
imported here.

Phase 1.1: the registry (capabilities, free-tier limits, list prices), one
adapter per provider behind a single `ChatProvider` contract, task -> model
policy, and a one-env-var provider override.

Phase 1.2: `ModelRouter` is the entry point everything above this layer uses. It
applies priority admission control (RPM/TPM buckets plus a persisted RPD
counter), full-jitter retries, two-tier circuit breakers and provider failover,
and records the route taken on every response.

Phase 1.3: a response cache in front of all of that, with three modes — `live`,
`cache_first` and `replay_only`. Tests and evals run in `replay_only`, so CI
never reaches a provider and identical inputs always replay identical bytes.

Phase 1.4: every call writes a token-ledger row (tokens, cost, outcome, run and
agent), and a per-run token ceiling refuses calls before they reach a provider so
a run degrades gracefully instead of burning a day's quota. Tracing (1.5) wraps
the router without changing it.
"""

from app.llm.base import ChatMessage, ChatProvider, ChatRequest, ChatResponse, Sampling, Usage
from app.llm.breaker import BreakerRegistry, CircuitBreaker
from app.llm.budget import BudgetGuard, CallContext, call_context, current_context
from app.llm.cache import InMemoryCacheStore, ResponseCache, cache_key
from app.llm.errors import (
    AllCandidatesFailedError,
    BudgetExhaustedError,
    CacheMissError,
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
from app.llm.ledger import CostRollup, InMemoryLedger, LedgerEntry, LedgerSink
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
    "BudgetExhaustedError",
    "BudgetGuard",
    "CacheMissError",
    "CallContext",
    "ChatMessage",
    "ChatProvider",
    "ChatRequest",
    "ChatResponse",
    "CircuitBreaker",
    "ContentBlockedError",
    "CostRollup",
    "DailyQuotaExhaustedError",
    "InMemoryCacheStore",
    "InMemoryLedger",
    "LLMError",
    "LedgerEntry",
    "LedgerSink",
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
    "ResponseCache",
    "RetryPolicy",
    "RouteStep",
    "Sampling",
    "Task",
    "Usage",
    "cache_key",
    "call_context",
    "current_context",
    "estimate_tokens",
    "with_retries",
]
