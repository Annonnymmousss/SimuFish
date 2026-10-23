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
from tests.unit.test_world_build_graph import HAPPY_SCRIPT, reply, rule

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
    # Two builds' worth of replies, then rules forever: one test builds the same
    # scenario twice, and the fork tests resume at rule derivation, which is the
    # only node that still runs. A script that runs dry silently becomes
    # "nothing was extracted", which is why it ends in something rather than
    # nothing.
    script = [*HAPPY_SCRIPT, *HAPPY_SCRIPT, reply({"rules": [rule("budget")]})]
    router, _ = build_router({"gemini-3.8-flash": script}, llm_mode="live")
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


# --------------------------------------------------------------- time travel


def checkpoints(api: TestClient, build_id: str) -> list[dict[str, Any]]:
    response = api.get(f"/api/v1/builds/{build_id}/checkpoints")
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def test_a_build_lists_one_checkpoint_per_node(api: TestClient) -> None:
    started = start_build(api)

    items = checkpoints(api, started["build_id"])

    # Consecutive and descending, ending at the input. A shape rather than
    # literal numbers, which move whenever the pipeline gains a node.
    assert [item["step"] for item in items] == list(range(len(items) - 2, -2, -1))
    assert [item["next"] for item in items][:2] == [["await_human_approval"], ["derive_rules"]]
    assert ["extract_entities"] in [item["next"] for item in items], "the chunk fan-out"
    assert items[-1]["source"] == "input"
    assert all(item["created_at"] for item in items)


def test_forking_from_a_checkpoint_produces_a_second_build_that_diverges(
    api: TestClient,
) -> None:
    """The phase's exit criterion, over real Postgres and real HTTP."""
    started = start_build(api)
    before_rules = next(
        item for item in checkpoints(api, started["build_id"]) if item["next"] == ["derive_rules"]
    )

    response = api.post(
        f"/api/v1/builds/{started['build_id']}/fork",
        json={
            "checkpoint_id": before_rules["checkpoint_id"],
            "scenario": "The same market, but the entrant prices at 499 INR per seat.",
        },
    )

    assert response.status_code == 201, response.text
    fork = response.json()
    assert fork["build_id"] != started["build_id"], "a second build, not a second branch"
    assert fork["status"] == "awaiting_approval", "it ran on from the fork point and stopped"
    assert fork["entities"] == started["entities"], "everything before the fork is shared"
    assert fork["forked_from"]["build_id"] == started["build_id"]
    assert fork["forked_from"]["step"] == before_rules["step"]

    # Approving the fork leaves the original exactly where it was.
    review(api, fork["build_id"], decision="approve")
    original = api.get(f"/api/v1/builds/{started['build_id']}").json()
    assert original["status"] == "awaiting_approval"
    assert original["provenance"] == []
    assert original["forked_from"] is None


def test_a_forked_build_is_labelled_in_its_own_history(api: TestClient) -> None:
    started = start_build(api)
    at = next(
        item for item in checkpoints(api, started["build_id"]) if item["next"] == ["derive_rules"]
    )
    fork = api.post(
        f"/api/v1/builds/{started['build_id']}/fork",
        json={"checkpoint_id": at["checkpoint_id"]},
    ).json()

    sources = [item["source"] for item in checkpoints(api, fork["build_id"])]

    assert "fork" in sources, "the lineage is readable from the history alone"


def test_forking_from_a_checkpoint_that_is_not_in_this_build_is_a_404(api: TestClient) -> None:
    started = start_build(api)

    response = api.post(
        f"/api/v1/builds/{started['build_id']}/fork", json={"checkpoint_id": str(uuid4())}
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_checkpoints_of_an_unknown_build_are_a_404(api: TestClient) -> None:
    response = api.get(f"/api/v1/builds/{uuid4()}/checkpoints")

    assert response.status_code == 404, "no history and no such build are different answers"


async def test_a_fork_owns_its_data_and_outlives_the_build_it_came_from(
    api: TestClient, database: Settings
) -> None:
    """Why the copy carries every channel version rather than only the changed ones.

    A fork that referenced the source thread's rows would be a fork in name only:
    deleting the original would gut it. So the source thread is deleted outright,
    and the fork is read back afterwards.
    """
    started = start_build(api)
    at = next(
        item for item in checkpoints(api, started["build_id"]) if item["next"] == ["derive_rules"]
    )
    fork = api.post(
        f"/api/v1/builds/{started['build_id']}/fork",
        json={"checkpoint_id": at["checkpoint_id"]},
    ).json()

    async with pooled_checkpointer(database) as saver:
        await saver.adelete_thread(started["build_id"])

    assert api.get(f"/api/v1/builds/{started['build_id']}").status_code == 404
    surviving = api.get(f"/api/v1/builds/{fork['build_id']}")
    assert surviving.status_code == 200
    body = surviving.json()
    assert body["entities"] == started["entities"], "its own copy, not a reference"
    assert body["rules"], "and the work it did after the fork"


# ------------------------------------------------------------- the graph report


def test_a_build_reports_the_shape_of_its_graph(api: TestClient) -> None:
    """Surfaced on every view of the build, so a reviewer is asked about the shape
    at the same moment they are asked to approve the contents."""
    body = start_build(api)

    report = body["graph"]
    assert report["entities"] == len(body["entities"])
    assert report["relationships"] == len(body["relationships"])
    assert 0.0 <= report["density"] <= 1.0
    assert report["components"] >= 1
    assert [name for name, _ in report["central"]], "somebody is central"


def test_the_report_flags_a_world_nothing_connects(api: TestClient) -> None:
    """The scripted world has two entities and one edge, so dropping the edge
    leaves two entities connected to nothing — which is exactly the finding."""
    started = start_build(api)
    assert started["relationships"], "the fixture has an edge to drop"

    revised = review(
        api,
        started["build_id"],
        decision="revise",
        edits={
            "drop_relationships": [
                f"{r['source']}|{r['type']}|{r['target']}" for r in started["relationships"]
            ]
        },
    )

    codes = {finding["code"] for finding in revised["graph"]["findings"]}
    assert "no_relationships" in codes
    assert "isolated_entity" in codes
    assert any(f["severity"] == "warning" for f in revised["graph"]["findings"])


def test_the_report_is_derived_so_it_cannot_disagree_with_the_draft(api: TestClient) -> None:
    """Dropping an entity changes the report on the very next read, because the
    report is computed from the draft rather than stored beside it."""
    started = start_build(api)
    before = started["graph"]["entities"]

    revised = review(
        api,
        started["build_id"],
        decision="revise",
        edits={"drop_entities": [started["entities"][-1]["name"]]},
    )

    assert revised["graph"]["entities"] == before - 1
    assert revised["graph"]["entities"] == len(revised["entities"])


def test_an_entity_s_place_in_the_world_is_queryable(api: TestClient) -> None:
    """The queries later phases need: who can this persona see, and how far does
    its influence travel."""
    started = start_build(api)
    name = started["entities"][0]["name"]

    response = api.get(f"/api/v1/builds/{started['build_id']}/graph/{name}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["entity"] == name
    assert {item["name"] for item in body["neighbours"]} <= {e["name"] for e in started["entities"]}
    assert all(item["direction"] in {"in", "out"} for item in body["neighbours"])
    assert name not in body["reach"], "reach excludes the entity asked about"
    assert body["communities"], "every entity is in some cluster"


def test_asking_about_an_entity_that_is_not_there_is_a_404(api: TestClient) -> None:
    started = start_build(api)

    response = api.get(f"/api/v1/builds/{started['build_id']}/graph/Ghost%20Corp")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_items_dropped_for_having_no_citation_are_visible_to_a_caller(api: TestClient) -> None:
    """Found while reading a live build: the pipeline named what it dropped in its
    logs and in state, but never over HTTP — which makes "named rather than
    silently discarded" untrue for anyone outside the process."""
    body = start_build(api)

    assert "uncited" in body
    assert body["uncited"] == [], "the scripted world quotes itself correctly"
