"""Worlds: approval creates one, editing never changes one.

The claim these tests exist for is that a stored world cannot move under a run
that cited it. That is tested the only way it can be — by editing a world and
then reading the version that was edited, which has to come back unchanged.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.integration.test_build_api import review, start_build

pytestmark = pytest.mark.integration


def approve(api: TestClient, build_id: str, by: str = "jatin") -> dict[str, Any]:
    body = review(api, build_id, decision="approve", by=by)
    assert body["status"] == "approved", body
    return body


def world(api: TestClient, world_id: str) -> dict[str, Any]:
    response = api.get(f"/api/v1/worlds/{world_id}")
    assert response.status_code == 200, response.text
    return dict(response.json())


def revise(api: TestClient, world_id: str, edits: dict[str, Any], by: str = "jatin") -> Any:
    return api.patch(f"/api/v1/worlds/{world_id}", json={"by": by, "edits": edits})


# -------------------------------------------------------------------- approval


def test_approving_a_build_creates_a_world(api: TestClient) -> None:
    """Approval is the moment a world comes into existence: before it the draft
    lives in the checkpoint, where review can still change it."""
    started = start_build(api)

    approved = approve(api, started["build_id"])

    assert approved["world_id"], "the response says which world it created"
    stored = world(api, approved["world_id"])
    assert stored["version"] == 1
    assert stored["scenario_id"], "and which scenario it belongs to"
    assert stored["approved_by_human"] is True
    assert [e["name"] for e in stored["entities"]] == [e["name"] for e in approved["entities"]]


def test_a_build_carries_no_world_until_it_is_approved(api: TestClient) -> None:
    started = start_build(api)

    assert started["world_id"] is None
    revised = review(api, started["build_id"], decision="revise", edits={"drop_rules": ["0"]})
    assert revised["world_id"] is None, "a revision is not an approval"


def test_the_world_records_the_rules_and_citations_the_build_produced(api: TestClient) -> None:
    started = start_build(api)

    stored = world(api, approve(api, started["build_id"])["world_id"])

    assert [rule["kind"] for rule in stored["rules"]] == [rule["kind"] for rule in started["rules"]]
    for item in [*stored["entities"], *stored["relationships"], *stored["rules"]]:
        assert item["provenance"], "a stored world is still citable"


def test_an_unknown_world_is_a_404(api: TestClient) -> None:
    response = api.get(f"/api/v1/worlds/{uuid4()}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# ------------------------------------------------------------------- revising


def test_editing_a_world_creates_the_next_version_and_leaves_the_first_alone(
    api: TestClient,
) -> None:
    """The requirement, enforced unconditionally rather than only once a run has
    referenced it: the version that was edited comes back unchanged."""
    first = world(api, approve(api, start_build(api)["build_id"])["world_id"])
    name = first["entities"][0]["name"]

    response = revise(api, first["id"], {"entities": {name: {"confidence": 0.42}}})

    assert response.status_code == 201, "a new resource, not an updated one"
    second = response.json()
    assert second["id"] != first["id"]
    assert second["version"] == first["version"] + 1
    assert second["entities"][0]["confidence"] == 0.42

    unchanged = world(api, first["id"])
    assert unchanged["entities"][0]["confidence"] == first["entities"][0]["confidence"]
    assert unchanged["version"] == 1


def test_an_edit_merges_fields_rather_than_replacing_the_entity(api: TestClient) -> None:
    """The same merge the review interrupt uses, so an edit cannot behave
    differently depending on which door it came through."""
    first = world(api, approve(api, start_build(api)["build_id"])["world_id"])
    before = first["entities"][0]

    second = revise(api, first["id"], {"entities": {before["name"]: {"summary": "Reworded."}}})

    entity = second.json()["entities"][0]
    assert entity["summary"] == "Reworded."
    assert entity["evidence"] == before["evidence"], "untouched fields survive"
    assert entity["provenance"] == before["provenance"], "and so do its citations"


def test_every_version_stays_listed_and_readable(api: TestClient) -> None:
    first = world(api, approve(api, start_build(api)["build_id"])["world_id"])
    name = first["entities"][0]["name"]
    revise(api, first["id"], {"entities": {name: {"confidence": 0.5}}})

    listed = api.get("/api/v1/worlds", params={"scenario_id": first["scenario_id"]})

    assert listed.status_code == 200
    items = listed.json()["items"]
    assert [item["version"] for item in items] == [2, 1], "newest first"
    assert all(api.get(f"/api/v1/worlds/{item['id']}").status_code == 200 for item in items)


def test_dropping_an_entity_takes_its_relationships_with_it(api: TestClient) -> None:
    """The merge already upholds the world's invariants, so this cannot produce a
    dangling edge: the edge goes with the entity. That is why the `World`
    construction in the service is a backstop rather than the thing doing the
    work — and the backstop stays, because the merge is not the only caller."""
    first = world(api, approve(api, start_build(api)["build_id"])["world_id"])
    assert first["relationships"], "the fixture has an edge"
    endpoint = first["relationships"][0]["target"]

    second = revise(api, first["id"], {"drop_entities": [endpoint]})

    assert second.status_code == 201
    body = second.json()
    assert endpoint not in [e["name"] for e in body["entities"]]
    assert body["relationships"] == [], "the edge went with it"
    assert world(api, first["id"])["relationships"] == first["relationships"], "v1 intact"


def test_an_edit_that_would_collide_two_entities_is_refused(api: TestClient) -> None:
    """4.1's invariants and 4.3's guards agreeing: renaming one entity onto
    another is refused, and no version is stored."""
    first = world(api, approve(api, start_build(api)["build_id"])["world_id"])
    names = [entity["name"] for entity in first["entities"]]
    assert len(names) > 1, "the fixture has two entities"

    response = revise(api, first["id"], {"entities": {names[0]: {"name": names[1]}}})

    assert response.status_code == 422
    listed = api.get("/api/v1/worlds", params={"scenario_id": first["scenario_id"]}).json()
    assert len(listed["items"]) == 1, "nothing was stored"


def test_a_refused_edit_says_why(api: TestClient) -> None:
    first = world(api, approve(api, start_build(api)["build_id"])["world_id"])

    response = revise(api, first["id"], {"entities": {"Ghost Corp": {"confidence": 0.1}}})

    assert response.status_code == 422
    assert "Ghost Corp" in str(response.json()["error"]["details"])


def test_an_edit_that_changes_nothing_is_not_a_version(api: TestClient) -> None:
    """A version per empty PATCH would make the history unreadable."""
    first = world(api, approve(api, start_build(api)["build_id"])["world_id"])

    response = revise(api, first["id"], {})

    assert response.status_code == 422
    assert "change something" in response.json()["error"]["message"]


def test_editing_a_world_that_does_not_exist_is_a_404(api: TestClient) -> None:
    response = revise(api, str(uuid4()), {"drop_rules": ["0"]})

    assert response.status_code == 404
