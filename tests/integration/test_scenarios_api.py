"""The reference vertical slice, end to end: router -> service -> repository -> Postgres."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration

PROMPT = "A new AI HR-tech startup enters the Indian SMB market at 999 INR per seat."


def _create(client: TestClient, **overrides: object) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": "AI HR-tech entrant",
        "prompt": PROMPT,
        "seed_docs": ["competitor memo"],
    }
    payload.update(overrides)
    response = client.post("/api/v1/scenarios", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_create_then_read(client: TestClient) -> None:
    created = _create(client)
    assert created["seed_docs"] == ["competitor memo"]

    fetched = client.get(f"/api/v1/scenarios/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == created


def test_list_is_newest_first_and_paginated(client: TestClient) -> None:
    _create(client, title="first")
    _create(client, title="second")

    body = client.get("/api/v1/scenarios", params={"limit": 1}).json()
    assert body["total"] == 2
    assert len(body["items"]) == 1
    assert body["items"][0]["title"] == "second"


def test_patch_updates_only_given_fields(client: TestClient) -> None:
    created = _create(client)
    response = client.patch(f"/api/v1/scenarios/{created['id']}", json={"title": "renamed"})
    assert response.status_code == 200
    updated = response.json()
    assert updated["title"] == "renamed"
    assert updated["prompt"] == created["prompt"]
    assert updated["seed_docs"] == created["seed_docs"]


def test_delete_then_404_with_error_envelope(client: TestClient) -> None:
    created = _create(client)
    assert client.delete(f"/api/v1/scenarios/{created['id']}").status_code == 204

    missing = client.get(f"/api/v1/scenarios/{created['id']}")
    assert missing.status_code == 404
    error = missing.json()["error"]
    assert error["code"] == "not_found"
    assert error["request_id"]
    assert error["details"]["scenario_id"] == created["id"]


def test_http_validation_error_uses_the_same_envelope(client: TestClient) -> None:
    response = client.post("/api/v1/scenarios", json={"title": "x", "prompt": "short"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "request_validation_error"


def test_domain_rule_violation_is_distinguishable_from_http_validation(
    client: TestClient,
) -> None:
    """A blank seed doc passes HTTP validation but violates a domain invariant."""
    response = client.post(
        "/api/v1/scenarios",
        json={"title": "blank doc", "prompt": PROMPT, "seed_docs": ["   "]},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "domain_validation_error"


def test_unknown_field_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/api/v1/scenarios",
        json={"title": "t", "prompt": PROMPT, "rounds": 20},
    )
    assert response.status_code == 422
