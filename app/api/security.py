"""Write protection: an API key guards every request that can change state.

Reads stay open. A public demo should be browsable by anyone, and nothing a GET
returns is secret: worlds, runs and reports are the artifacts being shown. What
must not be open is everything that *spends*: a world build, a run, a report or
an interview each burns provider quota that belongs to the deployment, and an
unauthenticated POST is how a public URL gets its free tier drained by a crawler.
So the line is drawn by HTTP method, not by route: a new write endpoint is
protected the day it is added, without anyone remembering to opt it in.

Enforced in middleware, not in a FastAPI dependency. A router-level dependency
was the first version, and its tests caught FastAPI resolving the route's own
dependencies (a database session) before it: an anonymous POST got a 503 for a
missing database instead of a 401, which in production means opening a session
for a caller who was about to be refused. The middleware runs before routing,
before the body is read and before any dependency. `api_key_scheme` remains as a
no-op dependency purely so OpenAPI (and `/docs`) declares the header.

With no key configured (local development) the check is off; `prod` refuses to
start without one (see `Settings`). The comparison is constant-time.
"""

from __future__ import annotations

import hmac

from fastapi.security import APIKeyHeader
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.exception_handlers import error_response
from app.core.errors import UnauthorizedError

API_KEY_HEADER = "X-API-Key"
#: Methods that cannot change state. Everything else needs the key.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

#: Documentation only: declares the scheme in OpenAPI. Never rejects.
api_key_scheme = APIKeyHeader(name=API_KEY_HEADER, auto_error=False, scheme_name="ApiKey")


def key_matches(supplied: bytes | None, expected: str) -> bool:
    """Compare the raw header bytes with the configured key, in constant time."""
    return supplied is not None and hmac.compare_digest(supplied, expected.encode())


class WriteKeyMiddleware:
    def __init__(self, app: ASGIApp, *, api_key: str | None, prefix: str) -> None:
        self.app = app
        self.api_key = api_key
        self.prefix = prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            self.api_key is not None
            and scope["type"] == "http"
            and scope["method"] not in SAFE_METHODS
            and scope["path"].startswith(self.prefix)
        ):
            supplied = dict(scope["headers"]).get(API_KEY_HEADER.lower().encode())
            if not key_matches(supplied, self.api_key):
                error = UnauthorizedError()
                response = error_response(
                    status=int(error.status), code=error.code, message=error.message
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
