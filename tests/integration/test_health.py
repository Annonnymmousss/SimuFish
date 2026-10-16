"""Health and readiness probes."""

from __future__ import annotations

import pytest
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
    components = response.json()["components"]
    assert components["database"]["status"] == "ok"
    assert components["model_registry"]["status"] == "ok"
    # Phase 5 flips this to "ok"; until then it must be honest about being off.
    assert components["embeddings"]["status"] == "disabled"


def test_request_id_header_is_echoed(client: TestClient) -> None:
    response = client.get("/healthz", headers={"X-Request-ID": "abc123"})
    assert response.headers["X-Request-ID"] == "abc123"


def test_openapi_schema_is_served(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    assert "/api/v1/scenarios" in schema["paths"]
