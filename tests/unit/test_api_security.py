"""Write protection, CORS and body caps (14.3) — on the real app, without a database.

`TestClient(app)` outside a `with` block skips the lifespan, so nothing connects
to Postgres or loads a model. That is enough here: the key check, CORS and the
size cap are all middleware, decided before a route is reached. A request that
gets *past* them fails at the route with 503 (no database), which is how these
tests tell "let through" from "refused".
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from app.api.exception_handlers import register_exception_handlers
from app.api.limits import BodySizeLimitMiddleware
from app.core.config import Settings
from app.main import create_app
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

KEY = "k" * 32
ORIGIN = "https://simufish.example"


def app_with(**overrides: object) -> TestClient:
    settings = Settings(cors_origins=ORIGIN, **overrides)  # type: ignore[arg-type]
    return TestClient(create_app(settings), raise_server_exceptions=False)


# --- the write key ---------------------------------------------------------


@pytest.mark.parametrize(
    "method, path",
    [
        ("POST", "/api/v1/scenarios"),
        ("PATCH", "/api/v1/scenarios/00000000-0000-0000-0000-000000000000"),
        ("POST", "/api/v1/runs"),
        ("POST", "/api/v1/runs/bundles"),
        ("POST", "/api/v1/builds/00000000-0000-0000-0000-000000000000/review"),
    ],
)
def test_writes_without_the_key_are_refused(method: str, path: str) -> None:
    client = app_with(api_key=KEY)
    for headers in ({}, {"X-API-Key": "wrong"}, {"X-API-Key": KEY[:-1]}):
        response = client.request(method, path, json={}, headers=headers)
        assert response.status_code == 401, (method, path, headers)
        assert response.json()["error"]["code"] == "unauthorized"


def test_the_right_key_gets_past_the_check() -> None:
    # Past the gate the request reaches the route, which fails for want of a
    # database (503): anything but 401 means the key check let it through.
    response = app_with(api_key=KEY).post("/api/v1/scenarios", json={}, headers={"X-API-Key": KEY})
    assert response.status_code == 503


def test_a_non_ascii_key_matches_its_utf8_bytes() -> None:
    # Header values arrive as raw bytes; decoding them as latin-1 and re-encoding
    # as UTF-8 once made any non-ASCII key impossible to match.
    key = "clé-" + "k" * 24
    response = app_with(api_key=key).post(
        "/api/v1/scenarios", json={}, headers=[(b"x-api-key", key.encode())]
    )
    assert response.status_code == 503


def test_reads_stay_open_and_no_key_means_open_writes() -> None:
    # Both reach the route and fail there, for want of a database.
    assert app_with(api_key=KEY).get("/api/v1/scenarios").status_code == 503
    assert app_with().post("/api/v1/scenarios", json={}).status_code == 503


def test_openapi_declares_the_key() -> None:
    schema = app_with(api_key=KEY).get("/openapi.json").json()
    assert schema["components"]["securitySchemes"]["ApiKey"] == {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
    }


# --- CORS --------------------------------------------------------------------


def preflight(client: TestClient, origin: str) -> dict[str, str]:
    response = client.options(
        "/api/v1/runs",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-api-key",
        },
    )
    return dict(response.headers)


def test_cors_allows_the_listed_origin_and_the_key_header() -> None:
    headers = preflight(app_with(api_key=KEY), ORIGIN)
    assert headers["access-control-allow-origin"] == ORIGIN
    assert "x-api-key" in headers["access-control-allow-headers"].lower()
    assert "access-control-allow-credentials" not in headers


def test_cors_refuses_other_origins() -> None:
    headers = preflight(app_with(api_key=KEY), "https://evil.example")
    assert "access-control-allow-origin" not in headers


# --- production guard ---------------------------------------------------------


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({}, "requires SIMUFISH_API_KEY"),
        ({"api_key": "short"}, "requires SIMUFISH_API_KEY"),
        ({"api_key": KEY, "cors_origins": "*"}, "allowlist"),
        ({"api_key": KEY, "max_bundle_bytes": 2048, "max_body_bytes": 4096}, "max_bundle"),
    ],
)
def test_production_refuses_to_start_unlocked(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(app_env="prod", **overrides)  # type: ignore[arg-type]


def test_a_locked_production_config_is_accepted() -> None:
    assert Settings(app_env="prod", api_key=KEY, cors_origins=ORIGIN).api_key == KEY


# --- body caps ------------------------------------------------------------------


@pytest.fixture
def echo() -> Iterator[TestClient]:
    app = FastAPI()
    register_exception_handlers(app)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=100, max_bundle_bytes=1_000)

    @app.post("/api/v1/runs/bundles")
    async def take(request: Request) -> dict[str, int]:
        return {"bytes": len(await request.body())}

    # A parsed JSON body, as real routes have. FastAPI converts any error raised
    # while it reads the body into a 400; a cap that relies on its exception
    # reaching the middleware returns 400 here, not 413.
    @app.post("/api/v1/scenarios")
    async def parse(body: dict[str, str]) -> dict[str, int]:
        return {"bytes": len(body.get("x", ""))}

    yield TestClient(app)


def test_a_declared_oversized_body_is_refused_before_reading(echo: TestClient) -> None:
    response = echo.post("/api/v1/scenarios", content=b"x" * 101)
    assert response.status_code == 413
    assert response.json()["error"] == {
        "code": "payload_too_large",
        "message": "The request body is too large.",
        "details": {"max_bytes": 100},
        "request_id": None,
    }


def test_a_chunked_oversized_body_is_refused_while_streaming(echo: TestClient) -> None:
    # A generator body is sent chunked, with no Content-Length to check up front,
    # into a route that parses JSON (the case that first came back as a 400).
    response = echo.post("/api/v1/scenarios", content=(b"x" * 40 for _ in range(4)))
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


def test_bodies_at_the_limit_pass_and_bundles_get_their_own_cap(echo: TestClient) -> None:
    body = b'{"x": "' + b"x" * 90 + b'"}'
    headers = {"Content-Type": "application/json"}
    assert echo.post("/api/v1/scenarios", content=body, headers=headers).json() == {"bytes": 90}
    assert echo.post("/api/v1/runs/bundles", content=b"x" * 900).json() == {"bytes": 900}
    assert echo.post("/api/v1/runs/bundles", content=b"x" * 1_001).status_code == 413


def test_the_real_app_caps_bodies() -> None:
    response = app_with(max_body_bytes=2_048).post(
        "/api/v1/scenarios", content=b"{" + b" " * 4_000 + b"}"
    )
    assert response.status_code == 413
