"""The approval interrupt round-tripping through the API, over real Postgres.

The point of these tests is the part the unit tests cannot show: each HTTP call
is a *separate* request that knows nothing about the last one, and the build is
still there. Nothing is held in memory between them — the draft, the pending
question and the history all come back out of the checkpoint.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from app.agents.graph.checkpointer import pooled_checkpointer
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.services.world_build import WorldBuildService
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.unit.test_llm_router import build_router
from tests.unit.test_world_build_graph import HAPPY_SCRIPT

pytestmark = pytest.mark.integration

SCENARIO = {
    "title": "AI HR-tech entrant, India",
    "prompt": "A new AI HR-tech startup enters the Indian SMB market at 999 INR per seat.",
    "seed_docs": [],
}


@pytest.fixture
def api(client: TestClient) -> TestClient:
    """The real app, with a scripted model behind its real world-build service.

    The service is rebuilt rather than patched so it closes over the scripted
    pipeline; it keeps the app's own checkpointer, which is the thing under test.
    """
    app = _app(client)
    # Two builds' worth of replies: one test builds the same scenario twice, and
    # a script that runs dry silently becomes "nothing was extracted".
    router, _ = build_router({"gemini-3.8-flash": HAPPY_SCRIPT * 2}, llm_mode="live")
    pipeline = LLMPipeline(router)
    app.state.llm = pipeline
    app.state.world_build = WorldBuildService(
        pipeline, app.state.checkpointer, settings=app.state.settings
    )
    return client


def _app(client: TestClient) -> FastAPI:
    app = client.app
    assert isinstance(app, FastAPI)
    return app


def new_scenario(api: TestClient) -> str:
    response = api.post("/api/v1/scenarios", json=SCENARIO)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def start_build(api: TestClient, scenario_id: str | None = None) -> dict[str, Any]:
    response = api.post(f"/api/v1/scenarios/{scenario_id or new_scenario(api)}/build")
    assert response.status_code == 201, response.text
    return dict(response.json())


def review(api: TestClient, build_id: str, **body: Any) -> dict[str, Any]:
    response = api.post(f"/api/v1/builds/{build_id}/review", json={"by": "jatin", **body})
    assert response.status_code == 200, response.text
    return dict(response.json())


# ------------------------------------------------------------------- the pause


def test_a_build_stops_for_review_and_says_what_it_wants(api: TestClient) -> None:
    body = start_build(api)

    assert body["status"] == "awaiting_approval"
    assert body["next"] == ["await_human_approval"]
    assert [entity["name"] for entity in body["entities"]] == ["Acme HR", "Beta Payroll"]
    assert body["pending_review"]["revision"] == 1
    assert body["pending_review"]["entity_keys"] == ["Acme HR", "Beta Payroll"]
    assert body["provenance"] == []


def test_the_pending_build_is_readable_from_a_later_request(api: TestClient) -> None:
    """A reviewer may arrive long after the build ran, and from another process:
    the answer comes out of Postgres, not out of whoever started it."""
    started = start_build(api)

    fetched = api.get(f"/api/v1/builds/{started['build_id']}")

    assert fetched.status_code == 200
    body = fetched.json()
    assert body["status"] == "awaiting_approval"
    assert body["entities"] == started["entities"]
    assert body["pending_review"] == started["pending_review"]
    assert body["checkpoint_id"], "the handle 3.5 forks from"


def test_an_unknown_build_is_a_404(api: TestClient) -> None:
    response = api.get(f"/api/v1/builds/{uuid4()}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# ------------------------------------------------------------------ the resume


def test_approving_through_the_api_completes_the_build(api: TestClient) -> None:
    started = start_build(api)

    body = review(api, started["build_id"], decision="approve", note="ship it")

    assert body["status"] == "approved"
    assert body["next"] == [], "the graph ran to the end"
    assert body["pending_review"] is None
    [entry] = body["provenance"]
    assert (entry["id"], entry["decision"], entry["by"]) == ("rev1", "approve", "jatin")
    assert entry["note"] == "ship it"
    assert entry["at"], "stamped by the service, so it survives a replay unchanged"


def test_an_edit_posted_over_http_is_merged_into_the_draft(api: TestClient) -> None:
    started = start_build(api)

    revised = review(
        api,
        started["build_id"],
        decision="revise",
        edits={"entities": {"Acme HR": {"confidence": 0.4, "summary": "A funded entrant."}}},
    )

    assert revised["status"] == "awaiting_approval", "a revision is not an approval"
    acme = revised["entities"][0]
    assert (acme["confidence"], acme["summary"]) == (0.4, "A funded entrant.")
    assert acme["evidence"] == started["entities"][0]["evidence"], "untouched fields survive"
    assert revised["pending_review"]["revision"] == 2
    changes = revised["provenance"][0]["changes"]
    assert {change["field"] for change in changes} == {"confidence", "summary"}

    approved = review(api, started["build_id"], decision="approve")
    assert approved["status"] == "approved"
    assert approved["entities"][0]["confidence"] == 0.4, "the edit is in the approved world"
    assert [entry["id"] for entry in approved["provenance"]] == ["rev1", "rev2"]


def test_a_refused_round_comes_back_with_its_reasons(api: TestClient) -> None:
    started = start_build(api)

    body = review(
        api,
        started["build_id"],
        decision="revise",
        edits={"entities": {"Ghost Corp": {"confidence": 0.1}}},
    )

    assert body["status"] == "awaiting_approval"
    assert body["rejected"] == ["entity 'Ghost Corp' is not in this draft"]
    assert body["entities"] == started["entities"], "nothing was applied"
    assert body["pending_review"]["rejected"] == body["rejected"]


def test_reviewing_a_build_that_is_not_waiting_is_a_conflict(api: TestClient) -> None:
    """Approving twice must not look like it worked."""
    started = start_build(api)
    review(api, started["build_id"], decision="approve")

    second = api.post(
        f"/api/v1/builds/{started['build_id']}/review",
        json={"decision": "approve", "by": "jatin"},
    )

    assert second.status_code == 409
    assert second.json()["error"]["code"] == "conflict"
    assert second.json()["error"]["details"]["status"] == "approved"


def test_a_malformed_edit_is_refused_at_the_boundary(api: TestClient) -> None:
    """The edit models carry the domain's own constraints, so a bad field never
    reaches the graph — where the only remedy would be to suspend and ask again."""
    started = start_build(api)

    response = api.post(
        f"/api/v1/builds/{started['build_id']}/review",
        json={
            "decision": "revise",
            "by": "jatin",
            "edits": {"entities": {"Acme HR": {"confidence": 4}}},
        },
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "request_validation_error"
    still_waiting = api.get(f"/api/v1/builds/{started['build_id']}").json()
    assert still_waiting["status"] == "awaiting_approval"
    assert still_waiting["provenance"] == [], "a refusal at the boundary is not a decision"


# ---------------------------------------------------------------- the database


def test_two_builds_of_the_same_scenario_do_not_share_a_history(api: TestClient) -> None:
    """A build gets its own id rather than the scenario's, so re-building after an
    edit starts a fresh history instead of colliding with an approved one."""
    scenario_id = new_scenario(api)
    first, second = start_build(api, scenario_id), start_build(api, scenario_id)

    assert first["build_id"] != second["build_id"]
    review(api, first["build_id"], decision="approve")

    assert api.get(f"/api/v1/builds/{second['build_id']}").json()["status"] == ("awaiting_approval")


async def test_the_build_survives_the_process_that_started_it(
    api: TestClient, database: Settings
) -> None:
    """The reason a build is checkpointed at all: a fresh service, with its own
    graph and its own connection, resumes a build it never started."""
    started = start_build(api)

    router, _ = build_router({"gemini-3.8-flash": list(HAPPY_SCRIPT)}, llm_mode="live")
    async with pooled_checkpointer(database) as saver:
        elsewhere = WorldBuildService(LLMPipeline(router), saver, settings=database)
        snapshot = await elsewhere.review(
            UUID(started["build_id"]), decision="approve", by="someone else"
        )

    assert snapshot.status == "approved"
    assert api.get(f"/api/v1/builds/{started['build_id']}").json()["provenance"][0]["by"] == (
        "someone else"
    )
