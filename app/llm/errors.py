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
        retryable: bool | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self.retry_after_s = retry_after_s
        # Some failures are retryable in general but not in this instance — e.g. an
        # empty completion is worth retrying unless it was empty *because* the
        # output budget ran out, which will happen again identically.
        if retryable is not None:
            self.retryable = retryable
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

    def with_route(self, route: list[dict[str, object]]) -> LLMError:
        """Attach the router's failover audit trail (which candidates were tried)."""
        self.details["route"] = route
        return self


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


class DailyQuotaExhaustedError(LLMError):
    """This model has spent its daily request or token allowance.

    Not retryable on this model — but the router can and should fail over, so it
    is distinct from a transient rate limit.
    """

    code = "daily_quota_exhausted"
    status = HTTPStatus.TOO_MANY_REQUESTS
    message = "The model's daily free-tier quota is exhausted."


class BudgetExhaustedError(LLMError):
    """A run hit its token ceiling.

    Never retryable and never a reason to fail over — the budget is per run, not
    per provider. The run executor is expected to stop the run gracefully and
    report what it has, rather than crash mid-round.
    """

    code = "budget_exhausted"
    status = HTTPStatus.TOO_MANY_REQUESTS
    message = "The run's token budget is exhausted."

    def __init__(
        self,
        message: str | None = None,
        *,
        run_id: object = None,
        spent: int = 0,
        ceiling: int = 0,
    ) -> None:
        super().__init__(message, cause=None)
        self.spent = spent
        self.ceiling = ceiling
        self.details.update(run_id=str(run_id) if run_id else None, spent=spent, ceiling=ceiling)


class RequestTooLargeError(LLMError):
    """The prompt cannot fit the model's context window.

    Raised before the call: paying a provider fifteen seconds to say the same
    thing is worse, and the fix (trim the context) is ours to make.
    """

    code = "request_too_large"
    status = HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    message = "The prompt does not fit the model's context window."


class CacheMissError(LLMError):
    """replay_only mode found no recorded response.

    Always a test or fixture problem, never a provider problem: the fix is to
    re-record, not to retry.
    """

    code = "cache_miss"
    status = HTTPStatus.SERVICE_UNAVAILABLE
    message = "No recorded response for this request."


class AllCandidatesFailedError(LLMError):
    """Every model in the failover chain was skipped or failed.

    `details["route"]` holds what was tried and why each one lost.
    """

    code = "all_candidates_failed"
    status = HTTPStatus.SERVICE_UNAVAILABLE
    message = "No model could serve this request."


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
