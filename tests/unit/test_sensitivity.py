"""Sweep inputs and declared-lever boundaries protect paired response curves."""

from decimal import Decimal

import pytest
from app.core.errors import ConflictError
from app.domain.sensitivity import SweepPlan
from app.services.sensitivity import lever_paths
from pydantic import ValidationError
from scripts.sweep_controls import plans

from tests.unit.test_run_provenance import payload


@pytest.mark.parametrize(
    "values",
    [
        (5, 10, 15),
        (5, 10, 10, 20),
        (20, 15, 10, 5),
        (1, 2, 3, 4),
        (0, 10, 15, 20),
        ("NaN", 10, 15, 20),
        ("Infinity", 10, 15, 20),
        (5.001, 10, 15, 20),
        (5, 10, 15, 10000000000000),
    ],
)
def test_sweep_rejects_bad_coverage(values):
    data = plans()[0].model_dump()
    data["values"] = values
    with pytest.raises(ValidationError):
        SweepPlan.model_validate(data)


def test_conditions_change_only_target_and_preserve_options():
    price, weight = plans()
    run, options = price.condition(Decimal(5))
    assert run.prices["Product"] == 5 and run.prices["Vendor"] == 10
    assert run.world == price.run.world and options == price.options
    run, options = weight.condition(Decimal("1.2"))
    assert run == weight.run
    assert options.persona_controls.retrieval_factors == {"relevance": 1.2}
    assert weight.options.persona_controls.retrieval_factors == {}
    assert price.condition(Decimal(10))[0] == price.condition(Decimal("10.00"))[0]


def test_fixed_horizon_and_matching_scheduler_are_required():
    data = plans()[0].model_dump()
    data["halting"]["convergence"] = True
    with pytest.raises(ValidationError, match="fixed horizon"):
        SweepPlan.model_validate(data)
    data = plans()[0].model_dump()
    data["scheduler"] = {"seed": 999}
    with pytest.raises(ValidationError, match="seed"):
        SweepPlan.model_validate(data)


def test_semantically_equal_values_have_same_plan_hash():
    plan = plans()[0]
    data = plan.model_dump()
    data["values"] = [str(v) + ".0" for v in (5, 10, 15, 20)]
    assert SweepPlan.model_validate(data).plan_hash == plan.plan_hash


def test_forbidden_changes_are_not_auto_declared_as_interventions():
    before = payload()
    after = before.model_copy(update={"scheduler": {"policy": "random"}})
    with pytest.raises(ConflictError, match="another input"):
        lever_paths(plans()[0], before, after)


def test_retrieval_declarations_include_only_selected_weight():
    before = payload(options={"persona_controls": {"retrieval_factors": {"relevance": 1.0}}})
    after = before.model_copy(
        update={"options": {"persona_controls": {"retrieval_factors": {"relevance": 1.2}}}}
    )
    assert lever_paths(plans()[1], before, after) == (
        "/options/persona_controls/retrieval_factors/relevance",
    )
    wrong = before.model_copy(update={"personas": {"buyer_a": {"weights": {"recency": 0.2}}}})
    with pytest.raises(ConflictError, match="another input"):
        lever_paths(plans()[1], before, wrong)


def test_retrieval_bounds_and_duplicate_metrics_are_rejected():
    data = plans()[1].model_dump()
    data["values"] = [0.8, 1, 1.1, 1.21]
    with pytest.raises(ValidationError, match=r"0\.8\.\.1\.2"):
        SweepPlan.model_validate(data)
    data = plans()[0].model_dump()
    data["metrics"] = ("price:Product", "price:Product")
    with pytest.raises(ValidationError, match="unique"):
        SweepPlan.model_validate(data)


@pytest.mark.parametrize("foreign_key", (True, False))
async def test_manifest_cannot_include_unrelated_cleanup_targets(tmp_path, foreign_key):
    import argparse
    import json
    from unittest.mock import Mock
    from uuid import uuid4

    from app.services.runs import RunService
    from scripts.sweep import execute

    plan = plans()[0]
    path = tmp_path / "plan.json"
    path.write_text(plan.model_dump_json())
    manifest = tmp_path / "refs.json"
    manifest.write_text(
        json.dumps(
            {
                "mode": "scripted",
                "plans": [plan.plan_hash],
                "refs": {
                    "foreign" if foreign_key else plan.plan_hash: {
                        "plan_hash": "foreign",
                        "groups": [str(uuid4()) for _ in range(4)],
                    }
                },
            }
        )
    )
    args = argparse.Namespace(
        plan=path, manifest=manifest, mode="recorded", output=tmp_path / "out.md"
    )
    with pytest.raises(ValueError, match="outside the declared"):
        await execute(args, Mock(spec=RunService))
    assert not args.output.exists()
