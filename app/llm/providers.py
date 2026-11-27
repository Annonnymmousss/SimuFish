"""One adapter for every provider.

The three providers we use are all reachable through a LangChain `BaseChatModel`,
so there is a single adapter parameterised by a per-provider builder plus a shared
error classifier. The classifier is the valuable part: provider SDKs raise
unrelated exception types for the same conditions, and Phase 1.2's retry and
circuit-breaker logic must not have to care.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from time import perf_counter
from typing import TYPE_CHECKING, Any

from pydantic import SecretStr

from app.core.config import Settings
from app.llm.base import ChatRequest, ChatResponse, Sampling, Usage, approx_tokens
from app.llm.errors import (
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
    RequestTooLargeError,
)
from app.llm.registry import ModelSpec, Provider

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

#: (spec, settings, sampling) -> a ready chat model.
ModelBuilder = Callable[[ModelSpec, Settings, Sampling], "BaseChatModel"]

_RETRY_AFTER = re.compile(r"retry[-_ ]?(?:after|in)[\"':=\s]+(\d+(?:\.\d+)?)", re.IGNORECASE)
_BLOCKED_FINISH = frozenset(
    {"safety", "recitation", "content_filter", "blocklist", "prohibited_content", "spii"}
)
_TRUNCATED_FINISH = frozenset({"max_tokens", "length", "model_length"})


# --------------------------------------------------------------------------- builders
# `max_retries=0` everywhere: retries, backoff and failover belong to the router
# (Phase 1.2), and a provider SDK retrying underneath it would corrupt the
# token-bucket accounting.


def _build_google(spec: ModelSpec, settings: Settings, sampling: Sampling) -> BaseChatModel:
    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model=spec.name,
        # The 3.x models are only served on v1; v1beta answers 404 for them.
        api_version="v1",
        google_api_key=SecretStr(settings.google_api_key or ""),
        # Leave unset for fixed-sampling models, which warn and ignore it.
        temperature=sampling.temperature if spec.supports_temperature else None,
        max_output_tokens=sampling.max_output_tokens,
        seed=sampling.seed,
        timeout=settings.llm_request_timeout_s,
        max_retries=0,
    )


def _build_groq(spec: ModelSpec, settings: Settings, sampling: Sampling) -> BaseChatModel:
    from langchain_groq import ChatGroq

    return ChatGroq(
        model_name=spec.name,
        groq_api_key=SecretStr(settings.groq_api_key or ""),
        temperature=sampling.temperature,
        max_tokens=sampling.max_output_tokens,
        # ChatGroq has no `seed` field; the Groq API takes it as a passthrough.
        model_kwargs={"seed": sampling.seed} if sampling.seed is not None else {},
        request_timeout=settings.llm_request_timeout_s,
        max_retries=0,
    )


def _build_ollama(spec: ModelSpec, settings: Settings, sampling: Sampling) -> BaseChatModel:
    from langchain_ollama import ChatOllama

    return ChatOllama(
        model=spec.name,
        base_url=settings.ollama_base_url,
        temperature=sampling.temperature,
        num_predict=sampling.max_output_tokens,
        seed=sampling.seed,
        client_kwargs={"timeout": settings.llm_request_timeout_s},
    )


BUILDERS: dict[Provider, ModelBuilder] = {
    "google": _build_google,
    "groq": _build_groq,
    "ollama": _build_ollama,
}

#: Providers that need a credential, and the setting that holds it.
_CREDENTIALS: dict[Provider, str] = {"google": "google_api_key", "groq": "groq_api_key"}


def is_configured(provider: Provider, settings: Settings) -> bool:
    """Ollama is local, so it counts as configured; hosted providers need a key."""
    attr = _CREDENTIALS.get(provider)
    return attr is None or bool(getattr(settings, attr, None))


# --------------------------------------------------------------------- classification


def _status_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "http_status", "status", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _retry_after_of(exc: BaseException, text: str) -> float | None:
    for attr in ("retry_after", "retry_delay"):
        value = getattr(exc, attr, None)
        seconds = getattr(value, "seconds", value)
        if isinstance(seconds, int | float) and not isinstance(seconds, bool):
            return float(seconds)
    match = _RETRY_AFTER.search(text)
    return float(match.group(1)) if match else None


def classify(exc: BaseException, *, provider: str, model: str) -> LLMError:
    """Map any provider exception onto our typed, retry-aware hierarchy.

    Matching is on HTTP status, exception class name and message text rather than
    SDK exception classes, so a provider SDK upgrade cannot silently turn a
    retryable rate limit into an unknown error.
    """
    if isinstance(exc, LLMError):
        return exc

    name = type(exc).__name__.lower()
    text = str(exc)
    haystack = f"{name} {text}".lower()
    status = _status_of(exc)
    kwargs: dict[str, Any] = {"provider": provider, "model": model, "cause": type(exc).__name__}

    def has(*needles: str) -> bool:
        return any(needle in haystack for needle in needles)

    if isinstance(exc, TimeoutError) or has("timeout", "timedout", "deadline"):
        return ProviderTimeoutError(f"{provider} timed out.", **kwargs)
    if status == 429 or has("rate limit", "ratelimit", "resourceexhausted", "quota", "too many"):
        if has("tokens per day", "requests per day", "(tpd)", "(rpd)"):
            return DailyQuotaExhaustedError(f"{provider} daily quota exhausted.", **kwargs)
        return RateLimitedError(
            f"{provider} rate limit hit.", retry_after_s=_retry_after_of(exc, text), **kwargs
        )
    if status == 413 or has("request too large", "context length", "reduce your message"):
        # Distinct from a rate limit: waiting does not help, but a model with a
        # bigger window might, so the router should fail over rather than retry.
        return RequestTooLargeError(f"{provider} rejected the request as too large.", **kwargs)
    if status in (401, 403) or has(
        "unauthenticated", "permissiondenied", "api key", "api_key", "unauthorized", "forbidden"
    ):
        return ProviderAuthError(f"{provider} rejected our credentials.", **kwargs)
    if (status in (404, 400) and has("model")) or has("notfound", "not found", "does not exist"):
        return ModelNotAvailableError(f"{provider} does not serve {model}.", **kwargs)
    if has("safety", "blocked", "recitation", "content filter", "content_filter"):
        return ContentBlockedError(f"{provider} blocked the request.", **kwargs)
    if (status is not None and status >= 500) or has(
        "unavailable", "connection", "connect", "overloaded", "internal", "socket", "dns"
    ):
        return ProviderUnavailableError(f"{provider} is unavailable.", **kwargs)
    return LLMError(f"{provider} call failed: {text[:200]}", **kwargs)


# ------------------------------------------------------------------ response parsing


def _as_text(content: Any) -> str:
    """Flatten LangChain content, which may be a string or a list of blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            part if isinstance(part, str) else str(part.get("text", ""))
            for part in content
            if isinstance(part, str) or (isinstance(part, dict) and part.get("type") != "thinking")
        ]
        return "".join(parts)
    return str(content or "")


def _finish_reason(message: Any) -> str | None:
    meta = getattr(message, "response_metadata", None) or {}
    for key in ("finish_reason", "done_reason", "stop_reason"):
        value = meta.get(key)
        if isinstance(value, str) and value:
            return value.lower()
    return None


def _usage(message: Any, request: ChatRequest, text: str) -> Usage:
    reported = getattr(message, "usage_metadata", None) or {}
    if not reported:
        token_usage = (getattr(message, "response_metadata", None) or {}).get("token_usage") or {}
        reported = {
            "input_tokens": token_usage.get("prompt_tokens"),
            "output_tokens": token_usage.get("completion_tokens"),
        }
    input_tokens, output_tokens = reported.get("input_tokens"), reported.get("output_tokens")
    if isinstance(input_tokens, int) and isinstance(output_tokens, int):
        return Usage(input_tokens=input_tokens, output_tokens=output_tokens)
    # Some providers omit usage; the Phase 1.4 ledger needs a number either way.
    return Usage(
        input_tokens=approx_tokens(request.prompt_chars),
        output_tokens=approx_tokens(text),
        estimated=True,
    )


# ------------------------------------------------------------------------- the adapter


class LangChainChatProvider:
    """A single model, called through LangChain, with normalised errors and usage."""

    def __init__(self, spec: ModelSpec, settings: Settings, builder: ModelBuilder) -> None:
        if not is_configured(spec.provider, settings):
            raise ProviderNotConfiguredError(
                f"Set SIMUFISH_{_CREDENTIALS[spec.provider].upper()} to use {spec.provider}.",
                provider=spec.provider,
                model=spec.name,
            )
        self._spec = spec
        self._settings = settings
        self._builder = builder
        # Sampling parameters are baked into the client at construction, so we
        # cache one client per distinct combination instead of passing kwargs at
        # call time (which the three SDKs accept in three different shapes).
        self._clients: dict[Sampling, BaseChatModel] = {}

    @property
    def spec(self) -> ModelSpec:
        return self._spec

    def chat_model(self, sampling: Sampling | None = None) -> BaseChatModel:
        """The underlying LangChain model — Phase 2 binds tools and schemas to it."""
        key = (sampling or Sampling()).for_spec(self._spec)
        if key not in self._clients:
            self._clients[key] = self._builder(self._spec, self._settings, key)
        return self._clients[key]

    async def complete(self, request: ChatRequest) -> ChatResponse:
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

        roles = {"system": SystemMessage, "user": HumanMessage, "assistant": AIMessage}
        payload = [roles[m.role](content=m.content) for m in request.messages]
        timeout = request.timeout_s or self._settings.llm_request_timeout_s
        started = perf_counter()
        try:
            client = self.chat_model(request.sampling)
            message = await asyncio.wait_for(client.ainvoke(payload), timeout)
        except TimeoutError as exc:
            raise ProviderTimeoutError(
                f"{self._spec.provider} exceeded {timeout:g}s.",
                provider=self._spec.provider,
                model=self._spec.name,
                cause=type(exc).__name__,
            ) from exc
        except Exception as exc:
            raise classify(exc, provider=self._spec.provider, model=self._spec.name) from exc

        latency_ms = round((perf_counter() - started) * 1000, 2)
        finish = _finish_reason(message)
        text = _as_text(getattr(message, "content", ""))

        if finish in _BLOCKED_FINISH:
            raise ContentBlockedError(
                f"{self._spec.provider} stopped with finish_reason={finish!r}.",
                provider=self._spec.provider,
                model=self._spec.name,
            )
        if not text.strip():
            starved = finish in _TRUNCATED_FINISH
            hint = (
                " The token budget was spent before any text was emitted"
                " — raise max_output_tokens (reasoning models spend it on thinking first)."
                if starved
                else ""
            )
            raise MalformedResponseError(
                f"{self._spec.provider} returned no text (finish_reason={finish!r}).{hint}",
                provider=self._spec.provider,
                model=self._spec.name,
                # Retrying the same prompt with the same ceiling starves identically:
                # fail over instead of burning three more attempts and the breaker.
                retryable=not starved,
            )

        return ChatResponse(
            text=text,
            model=self._spec.name,
            provider=self._spec.provider,
            usage=_usage(message, request, text),
            latency_ms=latency_ms,
            finish_reason=finish,
            truncated=finish in _TRUNCATED_FINISH,
        )
