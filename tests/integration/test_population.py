"""Real Postgres: generated populations survive interrupts and stay reviewable."""

from __future__ import annotations

from typing import Any

import pytest
from app.agents.middleware import LLMPipeline
from app.services.world_build import WorldBuildService
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.integration.test_build_api import new_scenario, review, start_build
from tests.integration.test_worlds_api import approve, revise, world
from tests.unit.test_llm_router import build_router
from tests.unit.test_world_build_graph import HAPPY_SCRIPT, relationship, reply

pytestmark = pytest.mark.integration


def test_sixteen_profiles_survive_service_restart_edit_and_approval(api: TestClient) -> None:
    draft = start_build(api)
    assert len(draft["agent_profiles"]) == 16
    assert draft["diversity"]["problems"] == []
    assert len(draft["pending_review"]["persona_keys"]) == 16
    assert draft["world_id"] is None
    app = api.app
    assert isinstance(app, FastAPI)
    router, models = build_router({"gemini-3.8-flash": []}, llm_mode="live")
    app.state.world_build = WorldBuildService(
        LLMPipeline(router),
        app.state.checkpointer,
        settings=app.state.settings,
    )
    fetched = api.get(f"/api/v1/builds/{draft['build_id']}").json()
    assert fetched["agent_profiles"] == draft["agent_profiles"]
    edited = review(
        api,
        draft["build_id"],
        decision="revise",
        edits={
            "personas": {
                "customer_smb_1": {
                    "name": "Careful buyer",
                    "traits": {**draft["agent_profiles"][0]["traits"], "skepticism": 0.95},
                    "resources": {"budget": 250, "attention": 10},
                }
            }
        },
    )
    assert edited["status"] == "awaiting_approval"
    assert edited["world_id"] is None
    assert edited["agent_profiles"][0]["name"] == "Careful buyer"
    assert edited["provenance"][-1]["changes"][0]["target"] == "persona"
    approved = approve(api, draft["build_id"])
    stored = world(api, approved["world_id"])
    assert stored["agent_profiles"] == edited["agent_profiles"]
    assert stored["agent_profiles"][0]["traits"]["skepticism"] == 0.95
    assert all(not model.calls for model in models.values()), (
        "resuming must not regenerate profiles"
    )


@pytest.mark.parametrize("kind", ["traits", "goals"])
def test_homogeneous_review_is_refused_atomically(api: TestClient, kind: str) -> None:
    draft = start_build(api)
    edits: dict[str, Any] = {
        "personas": {
            p["agent_id"]: {
                kind: dict.fromkeys(p["traits"], 0.5)
                if kind == "traits"
                else ["Everyone should agree."]
            }
            for p in draft["agent_profiles"]
        },
        "entities": {"Acme HR": {"summary": "This must not partially apply."}},
    }
    refused = review(api, draft["build_id"], decision="approve", edits=edits)
    assert refused["status"] == "awaiting_approval"
    assert refused["world_id"] is None
    assert refused["rejected"]
    assert refused["entities"] == draft["entities"]
    assert refused["agent_profiles"] == draft["agent_profiles"]
    assert refused["provenance"][-1]["rejections"]
    assert approve(api, draft["build_id"])["world_id"]


def test_profile_revision_creates_new_world_version(api: TestClient) -> None:
    first = world(api, approve(api, start_build(api)["build_id"])["world_id"])
    response = revise(api, first["id"], {"personas": {"customer_smb_1": {"name": "Revised buyer"}}})
    assert response.status_code == 201, response.text
    second = response.json()
    assert second["agent_profiles"][0]["name"] == "Revised buyer"
    assert second["version"] == first["version"] + 1
    assert world(api, first["id"])["agent_profiles"] == first["agent_profiles"]


def test_build_options_change_population_without_changing_extraction(api: TestClient) -> None:
    first = start_build(api)
    response = api.post(
        f"/api/v1/scenarios/{new_scenario(api)}/build", json={"count": 8, "seed": 22}
    )
    assert response.status_code == 201, response.text
    second = response.json()
    assert len(second["agent_profiles"]) == 8
    assert second["diversity"]["problems"] == []
    assert first["entities"] == second["entities"]
    assert first["agent_profiles"][0]["traits"] != second["agent_profiles"][0]["traits"]


def test_follows_strength_reaches_the_reviewed_world(api: TestClient) -> None:
    app = api.app
    assert isinstance(app, FastAPI)
    script = [
        HAPPY_SCRIPT[0],
        reply({"relationships": [relationship("Acme HR", "Beta Payroll", "follows")]}),
        HAPPY_SCRIPT[2],
    ]
    router, _ = build_router({"gemini-3.8-flash": script}, llm_mode="live")
    app.state.world_build = WorldBuildService(
        LLMPipeline(router), app.state.checkpointer, settings=app.state.settings
    )
    response = api.post(
        f"/api/v1/scenarios/{new_scenario(api)}/build",
        json={"bindings": {"customer_smb_1": "Acme HR", "startup_1": "Beta Payroll"}},
    )
    assert response.status_code == 201, response.text
    draft = response.json()
    profiles = {p["agent_id"]: p for p in draft["agent_profiles"]}
    assert profiles["customer_smb_1"]["trust"]["startup_1"] == 0.7
    assert profiles["startup_1"]["trust"]["customer_smb_1"] == 0.5
    stored = world(api, approve(api, draft["build_id"])["world_id"])
    assert stored["agent_profiles"] == draft["agent_profiles"]


@pytest.mark.parametrize(
    "bindings",
    [
        {"ghost": "Acme HR"},
        {"customer_smb_1": "Unknown entity"},
    ],
)
def test_invalid_graph_identity_is_a_validation_error(
    api: TestClient, bindings: dict[str, str]
) -> None:
    response = api.post(f"/api/v1/scenarios/{new_scenario(api)}/build", json={"bindings": bindings})
    assert response.status_code == 422, response.text
    assert "bindings" in response.text
