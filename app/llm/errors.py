"""Provider failures, typed by what the caller should do about them.

Phase 1.2 (retries, breakers, failover) reads `retryable` and `retry_after_s`
instead of re-inspecting provider exceptions, so classification happens exactly
once: in `app/llm/providers.py`.
"""

from __future__ import annotations

from http import HTTPStatus

from app.core.errors import AppError


class LLMError(AppError):
    code = "llm_error"
    status = HTTPStatus.BAD_GATEWAY
    message = "The model provider failed."
    retryable = False

    def __init__(
        self,
        message: str | None = None,
        *,
        provider: str | None = None,
        model: str | None = None,
        retry_after_s: float | None = None,
        cause: str | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self.retry_after_s = retry_after_s
        super().__init__(
            message,
            details={
                "provider": provider,
                "model": model,
                "retryable": self.retryable,
                "retry_after_s": retry_after_s,
                "cause": cause,
            },
        )


class ProviderNotConfiguredError(LLMError):
    """No credentials for this provider — a deployment problem, not a runtime blip."""

    code = "provider_not_configured"
    status = HTTPStatus.SERVICE_UNAVAILABLE
    message = "The provider is not configured."


class ProviderAuthError(LLMError):
    code = "provider_auth_error"
    status = HTTPStatus.BAD_GATEWAY
    message = "The provider rejected our credentials."


class ModelNotAvailableError(LLMError):
    code = "model_not_available"
    status = HTTPStatus.BAD_GATEWAY
    message = "The provider does not serve this model."


class RateLimitedError(LLMError):
    code = "rate_limited"
    status = HTTPStatus.TOO_MANY_REQUESTS
    message = "The provider rate limit was hit."
    retryable = True


class ProviderTimeoutError(LLMError):
    code = "provider_timeout"
    status = HTTPStatus.GATEWAY_TIMEOUT
    message = "The provider did not respond in time."
    retryable = True


class ProviderUnavailableError(LLMError):
    code = "provider_unavailable"
    status = HTTPStatus.SERVICE_UNAVAILABLE
    message = "The provider is unreachable or erroring."
    retryable = True


class ContentBlockedError(LLMError):
    """Safety filter or recitation block. Retrying the same prompt cannot help."""

    code = "content_blocked"
    status = HTTPStatus.UNPROCESSABLE_ENTITY
    message = "The provider blocked this request or response."


class MalformedResponseError(LLMError):
    """Empty or unusable completion. Worth one retry, then give up."""

    code = "malformed_response"
    status = HTTPStatus.BAD_GATEWAY
    message = "The provider returned an unusable response."
    retryable = True
