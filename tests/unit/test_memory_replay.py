"""Replay bytes and context integrity are portable; fresh rankings need not be."""

import json
from pathlib import Path
from shutil import copytree
from uuid import uuid4

import pytest
import yaml
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.llm.cache import FileCacheStore
from app.llm.ledger import InMemoryLedger
from app.llm.pool import ProviderPool
from app.llm.registry import ModelRegistry
from app.llm.router import ModelRouter

from tests.evals.memory_cases import load_suite
from tests.evals.memory_replay import load_replay_inputs
from tests.evals.memory_runner import PipelineAnswerer, PortableReplayAnswerer, evaluate_variant
from tests.unit.test_memory_runner import Caller, OracleRetriever

RECORDINGS = Path("tests/evals/fixtures/memory_answers")


@pytest.fixture(scope="module")
def suite():
    return load_suite()


def baseline(suite, directory=RECORDINGS):
    spec = ModelRegistry().resolve("persona_turn", override="google")
    return load_replay_inputs(
        directory, suite, suite.materialize(uuid4()), model=spec.name, split="test"
    )


async def test_all_126_frozen_inputs_replay_without_credentials_or_models(suite):
    inputs = baseline(suite)
    settings = Settings(
        llm_mode="replay_only",
        llm_provider_override="google",
        llm_failover=False,
        google_api_key=None,
        groq_api_key=None,
    )
    ledger = InMemoryLedger()
    pipeline = LLMPipeline(
        ModelRouter(
            settings,
            ProviderPool(settings),
            cache_store=FileCacheStore(RECORDINGS),
            ledger=ledger,
        )
    )
    answerer = PipelineAnswerer(pipeline)  # strict replay; no drift handling here
    for entry in inputs:
        result = await answerer.answer(entry.case, entry.observation)
        assert result["cache_hit"]
        assert "not_scored_reason" not in result
    assert len(inputs) == len(ledger.entries) == 126
    assert all(e.cache_hit for e in ledger.entries)
    assert sum(e.billable_tokens for e in ledger.entries) == 0


@pytest.mark.parametrize(
    "corruption",
    [
        "missing_record",
        "changed_record",
        "missing_case",
        "duplicate_case",
        "prompt",
        "dataset",
        "key",
        "private_context",
        "model",
        "split",
    ],
)
def test_corrupt_baseline_is_not_misclassified_as_context_drift(suite, tmp_path, corruption):
    directory = tmp_path / "answers"
    copytree(RECORDINGS, directory)
    manifest_path = directory / "manifest.yaml"
    data = yaml.safe_load(manifest_path.read_text())
    entry = data["items"][0]
    record = directory / f"{entry['key'][:16]}.json"
    if corruption == "missing_record":
        record.unlink()
    elif corruption == "changed_record":
        payload = json.loads(record.read_text())
        payload["response"]["text"] = "invented"
        record.write_text(json.dumps(payload))
    elif corruption == "missing_case":
        data["items"].pop()
    elif corruption == "duplicate_case":
        data["items"].append(entry)
    elif corruption == "prompt":
        data["prompt_version"] = "changed"
    elif corruption == "dataset":
        data["fixture_manifest_sha256"] = "changed"
    elif corruption == "key":
        entry["key"] = "changed"
    elif corruption == "private_context":
        entry["packed_ids"] = ["floor_v1_seller1"]
    elif corruption == "model":
        data["model"] = "changed"
    elif corruption == "split":
        data["split"] = "dev"
    manifest_path.write_text(yaml.safe_dump(data))
    with pytest.raises((ValueError, FileNotFoundError)):
        baseline(suite, directory)


async def test_changed_context_is_unscored_and_does_not_bias_dimension_accuracy(suite):
    from app.llm.errors import CacheMissError

    class OneMiss(Caller):
        async def complete(self, task, request, *, priority=None):
            if (
                "question: What value was reported for beta payroll monthly price"
                in request.messages[0].content
            ):
                raise CacheMissError("simulated cross-platform ranking change")
            return await super().complete(task, request, priority=priority)

    rows = suite.materialize(uuid4())
    retrievers = {a: OracleRetriever(suite, rows, a) for a in suite.corpus.agents}
    result = await evaluate_variant(
        suite,
        rows,
        retrievers.__getitem__,
        split="test",
        answerer=PortableReplayAnswerer(OneMiss('{"answer":null,"citations":[]}')),
    )
    assert result["replay_context_drift_count"] == 1
    assert result["answer_scored_count"] == 41
    extraction = result["dimensions"]["extraction"]
    assert extraction["scored"] == 7
    assert extraction["count"] == 8
    assert extraction["exact_accuracy"] is None  # never a cherry-picked 7-case mean
    assert result["answer_abstention_rate"] is None
    assert result["wrong_refusal_rate"] is None
    assert result["correct_abstention_rate"] == 1  # all ten abstention inputs were scored
    assert result["ranking"]["count"] == 32


async def test_real_cache_rejects_changed_context_without_reusing_original_answer(suite):
    from app.llm.errors import CacheMissError

    from tests.evals.memory_runner import observe

    original = baseline(suite)[0]
    rows = suite.materialize(uuid4())
    changed = observe(
        suite, rows, [], agent=original.case.agent, round_number=original.case.round, retrieval_ms=0
    )
    settings = Settings(
        llm_mode="replay_only",
        llm_provider_override="google",
        llm_failover=False,
        google_api_key=None,
        groq_api_key=None,
    )
    pipeline = LLMPipeline(
        ModelRouter(settings, ProviderPool(settings), cache_store=FileCacheStore(RECORDINGS))
    )
    with pytest.raises(CacheMissError):
        await PipelineAnswerer(pipeline).answer(original.case, changed)
    result = await PortableReplayAnswerer(pipeline).answer(original.case, changed)
    assert result == {"not_scored_reason": "retrieval_context_not_recorded"}
    assert "raw" not in result and "answer" not in result


def test_freeze_validates_before_replacing_previous_manifest(tmp_path):
    from tests.evals.memory_replay import freeze_report

    directory = tmp_path / "answers"
    copytree(RECORDINGS, directory)
    before = (directory / "manifest.yaml").read_bytes()
    freeze_report(Path("docs/results/memory-eval-2026-11-13-live.json"), directory)
    assert yaml.safe_load((directory / "manifest.yaml").read_text()) == yaml.safe_load(before)
    # An incomplete provider run must leave the last valid replay baseline intact.
    report = json.loads(Path("docs/results/memory-eval-2026-11-13-live.json").read_text())
    report["variants"]["full"]["abilities"][0]["answer"] = {"error": "timeout"}
    invalid = tmp_path / "incomplete.json"
    invalid.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="incomplete"):
        freeze_report(invalid, directory)
    assert (directory / "manifest.yaml").read_bytes() == before
