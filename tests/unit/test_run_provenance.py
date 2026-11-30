"""Config identity and comparison declarations are independent of run identity."""

import pytest
from app.domain.provenance import RunConfig, config_diff, validate_intervention


def payload(**updates):
    values = {
        "world": {"version": 1},
        "setup": {},
        "seed": 7,
        "scheduler": {"seed": 7},
        "halting": {},
        "memory": {"carry_memory": False},
        "options": {},
        "model_routes": {},
        "prompt_versions": {},
        "personas": {},
        "runtime": {},
    }
    return RunConfig(**(values | updates))


def test_canonical_hash_ignores_mapping_order_but_not_array_order():
    a = payload(options={"b": 2, "a": [1, 2]})
    b = payload(options={"a": [1, 2], "b": 2})
    assert a.config_hash == b.config_hash
    assert RunConfig.model_validate_json(a.model_dump_json()).config_hash == a.config_hash
    assert payload(options={"a": [2, 1], "b": 2}).config_hash != a.config_hash


@pytest.mark.parametrize(
    "field,value",
    [
        ("seed", 8),
        ("world", {"version": 2}),
        ("memory", {"carry_memory": True}),
        ("model_routes", {"persona_turn": ["another-model"]}),
        ("prompt_versions", {"persona.turn": "changed"}),
        ("personas", {"alice": {"temperature": 0.3, "weights": {"relevance": 0.4}}}),
        ("scheduler", {"policy": "random"}),
        ("runtime", {"source_digest": "other"}),
    ],
)
def test_experiment_inputs_change_the_hash(field, value):
    assert payload(**{field: value}).config_hash != payload().config_hash


def test_exact_leaf_declarations_reject_hidden_changes_and_parent_wildcards():
    a, b = payload(), payload(seed=8, scheduler={"seed": 8})
    changes = config_diff(a, b)
    assert {c.path for c in changes} == {"/seed", "/scheduler/seed"}
    for declarations in [
        (),
        ("/seed",),
        ("/seed", "/scheduler"),
        ("/*",),
        ("/seed", "/scheduler/seed", "/unused"),
    ]:
        with pytest.raises(ValueError, match="Declare exactly"):
            validate_intervention(changes, declarations)
    validate_intervention(changes, ("/seed", "/scheduler/seed"))
    validate_intervention(config_diff(a, a), ())
    with pytest.raises(ValueError):
        validate_intervention(changes, ("/seed", "/seed", "/scheduler/seed"))


def test_diff_escapes_pointer_keys_and_distinguishes_missing_null_and_scalar_types():
    a = payload(options={"a/b~c": None, "typed": True})
    b = payload(options={"typed": 1})
    changes = config_diff(a, b)
    assert changes[0].path == "/options/a~1b~0c"
    assert changes[0].left is changes[0].right is None
    assert changes[0].left_present and not changes[0].right_present
    assert changes[1].path == "/options/typed"
    assert a.config_hash != b.config_hash


def test_nonfinite_nested_values_cannot_be_hashed():
    with pytest.raises(ValueError):
        _ = payload(options={"bad": float("nan")}).config_hash
