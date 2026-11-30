"""Run input safeguards prevent hidden cross-run state and invalid risk values."""

import pytest
from app.domain.run_control import RunOptions
from pydantic import ValidationError


def test_carry_over_defaults_off_and_options_round_trip():
    options = RunOptions()
    assert options.carry_memory is False
    assert RunOptions.model_validate_json(options.model_dump_json()) == options


@pytest.mark.parametrize("risk", [-0.1, 1.1, float("nan"), float("inf")])
def test_risk_values_must_be_finite_fractions(risk):
    with pytest.raises(ValidationError):
        RunOptions(action_risks={"buyer_a": {"buy": risk}})
