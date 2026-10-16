"""One JSON error envelope for every failure mode."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.middleware import current_request_id

_log = get_logger("app.api.errors")


def _jsonable(value: Any) -> Any:
    """Coerce anything into something `json.dumps` accepts.

    Pydantic error dicts carry a `ctx` holding the original exception object,
    which is not serializable; details also travel from arbitrary call sites.
    """
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [_jsonable(v) for v in value]
    if isinstance(value, str | int | float | bool | None.__class__):
        return value
    return str(value)


def error_response(
    *, status: int, code: str, message: str, details: dict[str, Any] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": _jsonable(details or {}),
                "request_id": current_request_id(),
            }
        },
    )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        if exc.status >= 500:
            _log.error("app_error", code=exc.code, message=exc.message, details=exc.details)
        else:
            _log.info("app_error", code=exc.code, message=exc.message)
        return error_response(
            status=int(exc.status), code=exc.code, message=exc.message, details=exc.details
        )

    @app.exception_handler(RequestValidationError)
    async def _request_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(
            status=422,
            code="request_validation_error",
            message="The request body or parameters are invalid.",
            details={"violations": exc.errors()},  # sanitised by _jsonable
        )

    @app.exception_handler(IntegrityError)
    async def _integrity(_: Request, exc: IntegrityError) -> JSONResponse:
        _log.warning("db_integrity_error", error=str(exc.orig))
        return error_response(
            status=409,
            code="conflict",
            message="The request conflicts with the current state of the database.",
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return error_response(
            status=exc.status_code,
            code="http_error",
            message=str(exc.detail),
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        _log.exception("unhandled_error", error_type=type(exc).__name__)
        return error_response(
            status=500, code="internal_error", message="An unexpected error occurred."
        )
