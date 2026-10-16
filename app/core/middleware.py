"""Request-scoped context: a request id on every log line and response."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

REQUEST_ID_HEADER = "X-Request-ID"
_log = structlog.get_logger("app.request")


def current_request_id() -> str | None:
    value = structlog.contextvars.get_contextvars().get("request_id")
    return value if isinstance(value, str) else None


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Binds a request id into the log context and times every request."""

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
        )
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            _log.exception("request.failed", duration_ms=_ms(started))
            raise
        response.headers[REQUEST_ID_HEADER] = request_id
        if request.url.path not in ("/healthz", "/readyz"):
            _log.info("request.completed", status=response.status_code, duration_ms=_ms(started))
        return response


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)
