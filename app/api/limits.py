"""Request body caps, enforced before a handler (or a JSON parser) sees a byte.

Field validators already bound what a valid request may contain (five seed
documents of 20,000 characters, an 8,000-character prompt). They run *after*
the body has been read and parsed, though, so on their own they cap nothing:
a 2 GB POST is buffered and parsed first and rejected second. This middleware
rejects on the `Content-Length` header when there is one, and counts bytes as
they arrive when there is not (chunked uploads), so an oversized body is
refused at the size limit instead of after it has been held in memory.

Run-bundle import is the one endpoint that legitimately takes megabytes (a
101-round run with checkpoints is about 19 MB), so it has its own, larger cap.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.exception_handlers import error_response
from app.core.errors import PayloadTooLargeError

BUNDLE_IMPORT_SUFFIX = "/runs/bundles"


class _TooLarge(Exception):
    pass


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp, *, max_bytes: int, max_bundle_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.max_bundle_bytes = max_bundle_bytes

    def limit_for(self, path: str) -> int:
        return self.max_bundle_bytes if path.endswith(BUNDLE_IMPORT_SUFFIX) else self.max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope["path"])
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await self._reject(scope, receive, send, limit)
            return

        seen = 0
        rejected = False
        started = False

        async def counted() -> Message:
            nonlocal seen, rejected
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit and not rejected:
                    # Answer now, then stop the app reading. The exception cannot
                    # be relied on to reach us: FastAPI turns any error raised
                    # while parsing a body into its own 400, which is what the
                    # first version returned for chunked uploads.
                    rejected = True
                    if not started:
                        await self._reject(scope, receive, send, limit)
                    raise _TooLarge
            return message

        async def tracked(message: Message) -> None:
            nonlocal started
            if rejected:
                return  # the 413 has been sent; drop the app's own error response
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted, tracked)
        except _TooLarge:
            if not rejected:
                raise

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        error = PayloadTooLargeError(details={"max_bytes": limit})
        response = error_response(
            status=int(error.status), code=error.code, message=error.message, details=error.details
        )
        await response(scope, receive, send)
