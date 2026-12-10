"""Application error hierarchy.

Every error that reaches the API boundary is rendered as a single JSON shape:
    {"error": {"code", "message", "details", "request_id"}}
"""

from __future__ import annotations

from http import HTTPStatus


class AppError(Exception):
    """Base class for all expected application errors."""

    code = "internal_error"
    status = HTTPStatus.INTERNAL_SERVER_ERROR
    message = "An unexpected error occurred."

    def __init__(
        self, message: str | None = None, *, details: dict[str, object] | None = None
    ) -> None:
        self.message = message or self.message
        self.details = details or {}
        super().__init__(self.message)


class NotFoundError(AppError):
    code = "not_found"
    status = HTTPStatus.NOT_FOUND
    message = "Resource not found."


class ConflictError(AppError):
    code = "conflict"
    status = HTTPStatus.CONFLICT
    message = "Resource conflict."


class ProvenanceConflictError(ConflictError):
    """A policy mismatch cannot be retried as a transient ownership conflict."""


class DomainValidationError(AppError):
    """A domain invariant was violated (as opposed to a malformed HTTP request)."""

    code = "domain_validation_error"
    status = HTTPStatus.UNPROCESSABLE_ENTITY
    message = "The request violates a domain rule."


class DependencyUnavailableError(AppError):
    code = "dependency_unavailable"
    status = HTTPStatus.SERVICE_UNAVAILABLE
    message = "A required dependency is unavailable."


class UnauthorizedError(AppError):
    """A write was attempted without the API key this deployment requires."""

    code = "unauthorized"
    status = HTTPStatus.UNAUTHORIZED
    message = "This endpoint requires a valid X-API-Key header."


class PayloadTooLargeError(AppError):
    code = "payload_too_large"
    status = HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    message = "The request body is too large."
