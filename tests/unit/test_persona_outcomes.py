"""Provider availability cannot be counted as a behavioral choice."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.evals.persona_outcomes import TRANSIENT, AvailabilityOutcomes, ProviderUnavailable


@pytest.mark.parametrize("failure", sorted(TRANSIENT))
def test_outage_stops_cohort_and_is_not_a_permanent_observation(tmp_path: Path, failure: str):
    path = tmp_path / "outcomes.json"
    book = AvailabilityOutcomes(path, "manifest")
    item = {"source": "provider_error", "provider_failure": failure}
    with pytest.raises(ProviderUnavailable):
        book.record("key", item)
    saved = json.loads(path.read_text())
    assert saved["outcomes"] == {}
    assert saved["outage_history"] == [{"request_key": "key", "outcome": item}]
    item["source"] = "changed"
    assert book.data["outage_history"][0]["outcome"]["source"] == "provider_error"


def test_first_unusable_completion_is_immutable_and_manifest_scoped(tmp_path: Path):
    path = tmp_path / "outcomes.json"
    book = AvailabilityOutcomes(path, "manifest")
    original = {"source": "provider_error", "provider_failure": "malformed_response"}
    book.record("key", original)
    book.record("key", original)
    with pytest.raises(ValueError, match="immutable"):
        book.record("key", {**original, "action": "buy"})
    with pytest.raises(ValueError, match="different experiment"):
        AvailabilityOutcomes(path, "another-manifest")
    with pytest.raises(ValueError, match="unavailable"):
        book.record("other", {"source": "model"})
