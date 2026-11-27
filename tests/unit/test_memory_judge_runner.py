"""Orchestration tests use synthetic labels, never calibration evidence."""

import json

import pytest
import yaml
from app.core.config import Settings
from app.llm.base import ChatResponse, Usage
from app.llm.ledger import entry_for_response
from app.llm.registry import ModelRegistry
from scripts import eval_memory_judge as runner

from tests.evals.memory_judge import load_judge_inputs, select_samples
from tests.unit.test_memory_judge import model, synthetic_labels, synthetic_result


@pytest.mark.parametrize("state,total", [("pending", 30), ("low", 30), ("pass", 40)])
async def test_gate_controls_sampling_and_separates_costs(tmp_path, monkeypatch, state, total):
    cal, _ = select_samples(load_judge_inputs())
    labels = synthetic_labels(cal)
    if state == "pending":
        labels = labels.model_copy(update={"status": "pending"})
    path = tmp_path / "labels.yaml"
    path.write_text(yaml.safe_dump(labels.model_dump(mode="json")))
    calls = []

    async def fake_judge(pipeline, item, ordinal, judge_model):
        calls.append(item.id)
        verdict = "correct" if ordinal < 15 else "incorrect"
        if state == "low" and ordinal < 7:
            verdict = "incorrect"
        response = ChatResponse(
            text="synthetic",
            model=judge_model,
            provider="groq",
            usage=Usage(input_tokens=100, output_tokens=20),
            latency_ms=1,
        )
        await pipeline.router.ledger.record(
            entry_for_response(
                task="judge",
                spec=ModelRegistry().get(model()),
                response=response,
                attempts=1,
                failed_over=False,
                run_id=None,
                agent_id=None,
                prompt_version=None,
            )
        )
        return synthetic_result(item, ordinal, verdict)

    monkeypatch.setattr(runner, "judge_one", fake_judge)
    output = tmp_path / "report.json"
    report = await runner.run(Settings(), validation="human", labels_path=path, output=output)
    assert len(calls) == total and len(set(calls)) == total
    assert report["costs"]["calibration"]["calls"] == 30
    assert report["costs"]["sample"]["calls"] == total - 30
    assert report["costs"]["calibration"]["billable_tokens"] == 3600
    assert json.loads(output.read_text()) == report
    assert report["human_review"]["labels_sha256"]
    if state == "pass":
        assert report["status"] == "calibrated_sample"
        assert report["kappa"] == 1
        assert all(d["count"] == 2 for d in report["dimensions"].values())
    else:
        assert report["status"] == "scores_refused"
        assert report["kappa"] == (None if state == "pending" else pytest.approx(8 / 15))
        assert report["sample"] == []
        assert all(d["accuracy"] is None for d in report["dimensions"].values())


async def test_failed_new_run_invalidates_old_success(tmp_path, monkeypatch):
    output = tmp_path / "report.json"
    output.write_text('{"status": "calibrated_sample", "kappa": 1}')

    def broken_inputs():
        raise ValueError("corrupt frozen inputs")

    monkeypatch.setattr(runner, "load_judge_inputs", broken_inputs)
    with pytest.raises(ValueError, match="corrupt frozen inputs"):
        await runner.run(Settings(), output=output)
    report = json.loads(output.read_text())
    assert report["status"] == "scores_refused" and report["kappa"] is None
    assert all(d["accuracy"] is None for d in report["dimensions"].values())
    assert "corrupt frozen inputs" in output.with_suffix(".md").read_text()


@pytest.mark.parametrize("critical_failure,total", [(False, 70), (True, 60)])
async def test_default_constructed_gate_controls_scoring(
    tmp_path, monkeypatch, critical_failure, total
):
    from tests.evals.memory_judge_controls import control_suite

    controls = control_suite(load_judge_inputs()[0].source_model)
    expected = {c.item.id: c.expected for c in controls}
    calls = []

    async def fake_judge(pipeline, item, ordinal, judge_model):
        calls.append(item.id)
        verdict = expected.get(item.id, "correct")
        if critical_failure and ordinal == 8:
            verdict = "correct"  # Invalid-citation false positive.
        return synthetic_result(item, ordinal, verdict)

    monkeypatch.setattr(runner, "judge_one", fake_judge)
    report = await runner.run(Settings(), output=tmp_path / "report.json")
    assert len(calls) == total
    assert report["validation_method"] == "controls"
    assert report["kappa"] is None and "human_review" not in report
    assert report["control_validation"]["passed"] is (not critical_failure)
    if critical_failure:
        assert report["status"] == "scores_refused" and not report["sample"]
        assert all(d["accuracy"] is None for d in report["dimensions"].values())
    else:
        assert report["status"] == "validated_sample" and len(report["sample"]) == 10
        assert all(d["count"] == 2 for d in report["dimensions"].values())


async def test_interrupted_sample_never_leaves_a_success_report(tmp_path, monkeypatch):
    from tests.evals.memory_judge_controls import control_suite

    class InterruptedRun(BaseException):
        pass

    controls = control_suite(load_judge_inputs()[0].source_model)
    expected = {c.item.id: c.expected for c in controls}

    async def interrupted_judge(pipeline, item, ordinal, judge_model):
        if ordinal == 61:
            raise InterruptedRun
        return synthetic_result(item, ordinal, expected.get(item.id, "correct"))

    monkeypatch.setattr(runner, "judge_one", interrupted_judge)
    output = tmp_path / "report.json"
    with pytest.raises(InterruptedRun):
        await runner.run(Settings(), output=output)
    report = json.loads(output.read_text())
    assert report["status"] not in ("validated_sample", "calibrated_sample")
    assert all(d["accuracy"] is None for d in report["dimensions"].values())
    assert "scoring incomplete" in output.with_suffix(".md").read_text()
