"""Failures invalidate success; baseline changes are never implicit."""

import json

import pytest
from app.core.config import Settings
from scripts import check_memory_regression as runner


async def test_missing_baseline_refuses_before_measurement_and_invalidates_old_success(
    tmp_path, monkeypatch
):
    output = tmp_path / "results"
    output.mkdir()
    (output / "gate.json").write_text('{"passed":true,"status":"passed"}')

    async def forbidden(*args, **kwargs):
        raise AssertionError("must not measure without a baseline")

    monkeypatch.setattr(runner.eval_memory, "run", forbidden)
    result = await runner.run(Settings(), baseline_path=tmp_path / "missing.json", output=output)
    assert not result["passed"] and result["snapshot"] is None
    assert "FileNotFoundError" in result["failures"][0]
    assert not json.loads((output / "gate.json").read_text())["passed"]


async def test_failed_model_measurement_cannot_leave_previous_gate_success(tmp_path, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("model failed to warm")

    monkeypatch.setattr(runner.eval_memory, "run", broken)
    result = await runner.run(Settings(), output=tmp_path / "results")
    assert not result["passed"]
    assert "model failed to warm" in result["failures"][0]


async def test_explicit_baseline_creation_never_overwrites_existing_data(tmp_path, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    path = tmp_path / "baseline.json"
    path.write_text("leave this untouched")
    result = await runner.run(
        Settings(app_env="local"),
        baseline_path=path,
        output=tmp_path / "results",
        write_baseline=True,
    )
    assert not result["passed"] and "FileExistsError" in result["failures"][0]
    assert path.read_text() == "leave this untouched"


async def test_ci_cannot_create_a_new_baseline(tmp_path):
    path = tmp_path / "new-baseline.json"
    result = await runner.run(
        Settings(app_env="ci"), baseline_path=path, output=tmp_path / "results", write_baseline=True
    )
    assert not result["passed"] and "forbidden in CI" in result["failures"][0]
    assert not path.exists()


def test_failed_gate_exits_nonzero_for_ci(monkeypatch):
    async def failed(*args, **kwargs):
        return {"passed": False, "status": "failed", "failures": ["deliberately broken retriever"]}

    monkeypatch.setattr(runner, "run", failed)
    monkeypatch.setattr("sys.argv", ["check_memory_regression"])
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 1
