"""The benchmark cannot reward unavailable evidence or leak tuning families."""

from collections import Counter
from shutil import copytree
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.evals.memory_cases import CASES, MemorySuite, load_suite


@pytest.fixture(scope="module")
def suite():
    return load_suite()


def test_frozen_coverage_and_candidate_pressure(suite):
    assert len(suite.probes) == 50
    assert len(suite.questions) == 50
    assert len(suite.corpus.events) == 97
    assert len(suite.corpus.memories) == 359
    assert Counter(q.dimension for q in suite.questions) == {
        "extraction": 10,
        "multi_round": 10,
        "temporal": 10,
        "knowledge_updates": 10,
        "abstention": 10,
    }
    for agent in suite.corpus.agents:
        assert sum(m.eligible(agent, 20) for m in suite.corpus.memories) > 30
    assert Counter(p.split for p in suite.probes) == {"dev": 8, "test": 42}


def test_materialization_is_stable_and_run_isolated(suite):
    run = uuid4()
    first = suite.materialize(run)
    again = suite.materialize(run)
    other = suite.materialize(uuid4())
    assert {m.id for m in first.values()} == {m.id for m in again.values()}
    assert {m.id for m in first.values()}.isdisjoint(m.id for m in other.values())
    old = first["beta_price_v1_buyer1"]
    assert old.superseded_by == first["beta_price_v2_buyer1"].id
    assert old.source_event_ids == ("beta_price_v1",)
    assert old.provenance["actor_id"] == "seller1"


def test_replacement_boundary_is_exclusive(suite):
    old = next(m for m in suite.corpus.memories if m.id == "beta_price_v1_buyer1")
    new = next(m for m in suite.corpus.memories if m.id == old.superseded_by)
    assert old.eligible("buyer1", new.round - 1)
    assert not new.eligible("buyer1", new.round - 1)
    assert not old.eligible("buyer1", new.round)
    assert new.eligible("buyer1", new.round)
    assert not new.eligible("seller1", 20)


@pytest.mark.parametrize(
    "change",
    [
        "unknown_gold",
        "private_gold",
        "future_gold",
        "stale_gold",
        "overlap",
        "unknown_forbidden",
        "split",
        "source",
        "audience",
        "replacement",
        "missing_observation",
        "duplicate_memory",
        "schedule",
        "empty_answer",
        "abstention_answer",
        "abstention_evidence",
        "duplicate_question",
        "coverage",
    ],
)
def test_corrupt_labels_are_rejected(suite, change):
    raw = suite.model_dump(mode="json")
    p = raw["probes"][0]
    if change in {"unknown_gold", "private_gold", "future_gold", "stale_gold"}:
        p["relevant"] = {
            {
                "unknown_gold": "missing",
                "private_gold": "floor_v1_seller1",
                "future_gold": "beta_price_v3_buyer1",
                "stale_gold": "beta_price_v1_buyer1",
            }[change]: 2
        }
        if change == "stale_gold":
            p["round"] = 20
    elif change == "overlap":
        p["forbidden"] = list(p["relevant"])
    elif change == "unknown_forbidden":
        p["forbidden"] = ["missing"]
    elif change == "split":
        p["split"] = "dev"
    elif change == "source":
        raw["corpus"]["memories"][0]["event_id"] = "missing"
    elif change == "audience":
        next(e for e in raw["corpus"]["events"] if e["id"] == "beta_price_v1")["visibility"] = (
            "private"
        )
    elif change == "replacement":
        raw["corpus"]["memories"][0]["superseded_by"] = "gamma_price_v2_buyer1"
    elif change == "missing_observation":
        raw["corpus"]["memories"].pop()
    elif change == "duplicate_memory":
        raw["corpus"]["memories"].append(raw["corpus"]["memories"][0])
    elif change == "schedule":
        raw["corpus"]["rounds"][0]["event_ids"].pop()
    elif change == "empty_answer":
        raw["questions"][0]["answer"] = ""
    elif change == "abstention_answer":
        raw["questions"][-1]["answer"] = "invented"
    elif change == "abstention_evidence":
        raw["questions"][-1]["evidence"] = ["beta_price_v3_regulator1"]
    elif change == "duplicate_question":
        raw["questions"][0]["id"] = p["id"]
    elif change == "coverage":
        raw["questions"].pop()
    with pytest.raises((ValueError, ValidationError)):
        MemorySuite.model_validate(raw).validate_labels()


def test_freeze_detects_even_semantically_neutral_edits(tmp_path):
    directory = tmp_path / "cases"
    copytree(CASES, directory)
    path = directory / "golden_run.yaml"
    path.write_text(path.read_text() + "\n")
    with pytest.raises(ValueError, match="frozen fixture changed"):
        load_suite(directory)
