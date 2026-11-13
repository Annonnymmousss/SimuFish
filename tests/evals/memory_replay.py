"""Validate and replay frozen answer inputs independently of numeric retrieval.

Exact request keys remain mandatory. Baseline integrity is checked before fresh
retrieval is allowed to mark a new context as unrecorded rather than as failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

import yaml
from app.agents.prompts import PromptRegistry
from app.domain.memory import Memory
from app.llm.cache import cache_key
from app.llm.registry import ModelRegistry

from tests.evals.memory_cases import (
    CASES,
    AbilityCase,
    FixtureModel,
    MemorySuite,
    Split,
    load_suite,
)
from tests.evals.memory_runner import Observation, answer_request, observe


class RecordedInput(FixtureModel):
    variant: Literal["full", "cosine-only", "no-rerank"]
    question_id: str
    packed_ids: tuple[str, ...]
    key: str
    sha256: str


class ReplayManifest(FixtureModel):
    version: Literal[1]
    split: Split
    model: str
    prompt_version: str
    fixture_manifest_sha256: str
    items: tuple[RecordedInput, ...]


@dataclass(frozen=True)
class FrozenAnswerInput:
    variant: str
    case: AbilityCase
    observation: Observation


def load_replay_inputs(
    directory: Path,
    suite: MemorySuite,
    rows: dict[str, Memory],
    *,
    model: str,
    split: Split,
) -> tuple[FrozenAnswerInput, ...]:
    """Reject missing/tampered recordings, changed prompts/data and incomplete suites."""
    manifest = ReplayManifest.model_validate(
        yaml.safe_load((directory / "manifest.yaml").read_text())
    )
    return validate_replay_inputs(manifest, directory, suite, rows, model=model, split=split)


def validate_replay_inputs(
    manifest: ReplayManifest,
    directory: Path,
    suite: MemorySuite,
    rows: dict[str, Memory],
    *,
    model: str,
    split: Split,
) -> tuple[FrozenAnswerInput, ...]:
    if manifest.model != model or manifest.split != split:
        raise ValueError(
            "no frozen answer baseline for requested model/split; use --answers off/live"
        )
    if (
        manifest.prompt_version != PromptRegistry().version("memory.eval_answer")
        or manifest.fixture_manifest_sha256
        != hashlib.sha256((CASES / "manifest.json").read_bytes()).hexdigest()
    ):
        raise ValueError("frozen answer prompt or dataset changed")
    questions = {q.id: q for q in suite.questions if q.split == split}
    expected = {(v, qid) for v in ("full", "cosine-only", "no-rerank") for qid in questions}
    pairs = [(item.variant, item.question_id) for item in manifest.items]
    if len(set(pairs)) != len(pairs) or set(pairs) != expected:
        raise ValueError("frozen answer baseline must cover every variant/question exactly once")
    spec = ModelRegistry().get(model)
    result = []
    for item in manifest.items:
        case = questions[item.question_id]
        observation = observe(
            suite,
            rows,
            [rows[mid] for mid in item.packed_ids],
            agent=case.agent,
            round_number=case.round,
            retrieval_ms=0,
        )
        if observation.violations or observation.packed_ids != item.packed_ids:
            raise ValueError("frozen answer context contains ineligible or unpackable evidence")
        request = answer_request(case, observation)
        if cache_key(spec, request) != item.key:
            raise ValueError("frozen answer input does not match recorded request key")
        path = directory / f"{item.key[:16]}.json"
        payload = path.read_bytes()  # missing baseline files must fail, never become context drift
        if hashlib.sha256(payload).hexdigest() != item.sha256:
            raise ValueError(f"frozen answer recording changed: {path.name}")
        record = json.loads(payload)
        if record["key"] != item.key or record["response"]["model"] != model:
            raise ValueError("frozen answer recording key/model mismatch")
        result.append(FrozenAnswerInput(item.variant, case, observation))
    return tuple(result)


def freeze_report(report_path: Path, directory: Path) -> None:
    """Freeze only actual recorded inputs after an explicit live/cache-first run.

    Validate the complete replacement before touching a previous manifest. No
    provider is called and no answer/gold label is rewritten by this operation.
    """
    report = json.loads(report_path.read_text())
    if report["answer_mode"] not in {"live", "cache_first"}:
        raise ValueError("freeze requires a live/cache-first answer report")
    suite = load_suite()
    rows = suite.materialize(uuid4())
    questions = {q.id: q for q in suite.questions}
    models = {
        item["answer"].get("model")
        for row in report["variants"].values()
        for item in row["abilities"]
    }
    if None in models or len(models) != 1:
        raise ValueError("cannot freeze incomplete or mixed-model answer results")
    model = models.pop()
    spec = ModelRegistry().get(model)
    items = []
    for variant, row in report["variants"].items():
        for item in row["abilities"]:
            case = questions[item["id"]]
            observation = observe(
                suite,
                rows,
                [rows[mid] for mid in item["packed_ids"]],
                agent=case.agent,
                round_number=case.round,
                retrieval_ms=0,
            )
            key = cache_key(spec, answer_request(case, observation))
            path = directory / f"{key[:16]}.json"
            items.append(
                {
                    "variant": variant,
                    "question_id": case.id,
                    "packed_ids": item["packed_ids"],
                    "key": key,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )
    manifest = ReplayManifest.model_validate(
        {
            "version": 1,
            "split": report["split"],
            "model": model,
            "prompt_version": report["answer_prompt_version"],
            "fixture_manifest_sha256": report["fixture_manifest_sha256"],
            "items": items,
        }
    )
    validate_replay_inputs(manifest, directory, suite, rows, model=model, split=manifest.split)
    (directory / "manifest.yaml").write_text(
        yaml.safe_dump(manifest.model_dump(mode="json"), sort_keys=False)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Freeze validated memory answer replay inputs")
    parser.add_argument("--freeze-report", required=True, type=Path)
    parser.add_argument(
        "--recordings", type=Path, default=Path("tests/evals/fixtures/memory_answers")
    )
    args = parser.parse_args()
    freeze_report(args.freeze_report, args.recordings)
