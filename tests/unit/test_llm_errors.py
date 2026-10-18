"""Provider exceptions must land on the right side of 'should we retry this?'.

Classification is matched on status codes, class names and message text — never on
SDK exception classes — so these stubs are a faithful test of the real path.
"""

from __future__ import annotations

import pytest
from app.llm.errors import (
    ContentBlockedError,
    LLMError,
    ModelNotAvailableError,
    ProviderAuthError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitedError,
    RequestTooLargeError,
)
from app.llm.providers import classify


def _exc(name: str, message: str = "", **attrs: object) -> Exception:
    return type(name, (Exception,), {})(message) if not attrs else _with_attrs(name, message, attrs)


def _with_attrs(name: str, message: str, attrs: dict[str, object]) -> Exception:
    exc = type(name, (Exception,), {})(message)
    for key, value in attrs.items():
        setattr(exc, key, value)
    return exc


@pytest.mark.parametrize(
    ("exc", "expected", "retryable"),
    [
        (TimeoutError(), ProviderTimeoutError, True),
        (_exc("DeadlineExceeded", "deadline exceeded"), ProviderTimeoutError, True),
        (_exc("ResourceExhausted", "429 quota exceeded"), RateLimitedError, True),
        (_exc("APIStatusError", "slow down", status_code=429), RateLimitedError, True),
        (_exc("PermissionDenied", "API key not valid"), ProviderAuthError, False),
        (_exc("AuthError", "nope", status_code=401), ProviderAuthError, False),
        (
            _exc("NotFoundError", "model does not exist", status_code=404),
            ModelNotAvailableError,
            False,
        ),
        (_exc("BlockedPromptException", "blocked by safety settings"), ContentBlockedError, False),
        (_exc("InternalServerError", "boom", status_code=503), ProviderUnavailableError, True),
        (_exc("APIConnectionError", "connection refused"), ProviderUnavailableError, True),
        (_exc("ValueError", "something odd"), LLMError, False),
    ],
)
def test_classification(exc: Exception, expected: type[LLMError], retryable: bool) -> None:
    error = classify(exc, provider="groq", model="openai/gpt-oss-20b")
    assert type(error) is expected
    assert error.retryable is retryable
    assert error.provider == "groq"
    assert error.details["cause"] == type(exc).__name__


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (_exc("RateLimit", "rate limit reached, retry after 7.5 seconds"), 7.5),
        (_exc("RateLimit", "429", retry_after=30), 30.0),
        (_exc("RateLimit", "429 too many requests"), None),
    ],
)
def test_rate_limit_carries_retry_after(exc: Exception, expected: float | None) -> None:
    """Phase 1.2 waits this long instead of guessing."""
    error = classify(exc, provider="google", model="gemini-2.5-flash")
    assert isinstance(error, RateLimitedError)
    assert error.retry_after_s == expected


def test_already_typed_errors_pass_through_unchanged() -> None:
    original = RateLimitedError("x", provider="google", model="m")
    assert classify(original, provider="groq", model="other") is original


def test_auth_error_is_not_retryable_even_with_a_5xx_sounding_message() -> None:
    error = classify(_exc("Err", "invalid api key", status_code=403), provider="google", model="m")
    assert isinstance(error, ProviderAuthError)
    assert error.retryable is False


@pytest.mark.parametrize(
    "exc",
    [
        _exc("APIStatusError", "Request too large for model", status_code=413),
        _exc("BadRequest", "This model's maximum context length is 131072 tokens"),
        _exc("Err", "please reduce your message size and try again"),
    ],
    ids=["413", "context-length", "reduce-message"],
)
def test_an_oversized_request_is_not_mistaken_for_a_rate_limit(exc: Exception) -> None:
    """Waiting cannot help, but a model with a bigger window might — so fail over."""
    error = classify(exc, provider="groq", model="openai/gpt-oss-20b")
    assert isinstance(error, RequestTooLargeError)
    assert error.retryable is False
