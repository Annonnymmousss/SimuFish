"""Health and readiness probes."""

from __future__ import annotations

from typing import cast

import pytest
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.main import create_app
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration


def test_healthz_is_dependency_free(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["env"] == "ci"


def test_readyz_reports_every_component(client: TestClient) -> None:
    response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    components = body["components"]
    assert components["database"]["status"] == "ok"
    assert components["llm_providers"]["status"] == "ok"
    assert "forced to ollama" in (components["llm_providers"]["detail"] or "")
    # Phase 5 flips this to "ok"; until then it must be honest about being off.
    assert components["embeddings"]["status"] == "disabled"


def test_readyz_is_not_ready_when_a_task_has_no_provider_credentials(
    database: Settings,
) -> None:
    """Missing LLM credentials are a deployment fault, not a warning: fail the probe."""
    unconfigured = Settings(
        database_url=database.database_url,
        app_env="ci",
        google_api_key=None,
        groq_api_key=None,
        llm_provider_override=None,
    )
    with TestClient(create_app(unconfigured)) as client:
        response = client.get("/readyz")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    providers = body["components"]["llm_providers"]
    assert providers["status"] == "error"
    # It must name what is missing, not just say "error".
    assert "world_build" in (providers["detail"] or "")
    # ...and an unrelated component stays healthy.
    assert body["components"]["database"]["status"] == "ok"


def test_request_id_header_is_echoed(client: TestClient) -> None:
    response = client.get("/healthz", headers={"X-Request-ID": "abc123"})
    assert response.headers["X-Request-ID"] == "abc123"


def test_openapi_schema_is_served(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    assert "/api/v1/scenarios" in schema["paths"]


def test_the_app_publishes_only_the_protected_llm_handle(client: TestClient) -> None:
    """The default path must be the safe one.

    If `app.state` carried a bare router, a future caller would eventually reach
    for it and send an unscrubbed, unbounded prompt — so the raw router is not
    published at all.
    """
    state = cast(FastAPI, client.app).state

    assert isinstance(state.llm, LLMPipeline)
    assert state.llm.middleware_names[0] == "scrub_secrets"
    assert not hasattr(state, "llm_router"), "a bare router must not be reachable"
