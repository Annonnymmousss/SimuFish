"""Canonical run inputs and exact, auditable comparison declarations."""

from __future__ import annotations

import hashlib
import json
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, JsonValue

from app.domain.broadcast import Value


class RunConfig(Value):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    schema_version: Literal[1] = 1
    world: dict[str, JsonValue]
    setup: dict[str, JsonValue]
    seed: int = Field(ge=0)
    scheduler: dict[str, JsonValue]
    halting: dict[str, JsonValue]
    memory: dict[str, JsonValue]
    options: dict[str, JsonValue]
    model_routes: dict[str, JsonValue]
    prompt_versions: dict[str, str]
    personas: dict[str, JsonValue]
    runtime: dict[str, JsonValue]

    @property
    def config_hash(self) -> str:
        # Hash only the payload. Run identity, control intent and the hash itself
        # cannot change the identity of an experiment's input configuration.
        def normalize(value: JsonValue) -> JsonValue:
            if isinstance(value, dict):
                return {key: normalize(item) for key, item in value.items()}
            if isinstance(value, list):
                return [normalize(item) for item in value]
            return 0.0 if isinstance(value, float) and value == 0 else value

        payload = json.dumps(
            normalize(self.model_dump(mode="json")),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        return hashlib.sha256(payload.encode()).hexdigest()


class RunProvenance(Value):
    run_id: UUID
    config_hash: str
    config: RunConfig


class ConfigDifference(Value):
    path: str
    left: JsonValue
    right: JsonValue
    left_present: bool = True
    right_present: bool = True


class ConfigComparison(Value):
    left: RunProvenance
    right: RunProvenance
    differences: tuple[ConfigDifference, ...]


def config_diff(left: RunConfig, right: RunConfig) -> tuple[ConfigDifference, ...]:
    """Sorted JSON Pointer leaves; missing and explicit null are distinct."""
    changes: list[ConfigDifference] = []

    def visit(a: JsonValue, b: JsonValue, path: str) -> None:
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(a.keys() | b.keys()):
                child = path + "/" + key.replace("~", "~0").replace("/", "~1")
                if key not in a or key not in b:
                    changes.append(
                        ConfigDifference(
                            path=child,
                            left=a.get(key),
                            right=b.get(key),
                            left_present=key in a,
                            right_present=key in b,
                        )
                    )
                else:
                    visit(a[key], b[key], child)
        elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for index, (av, bv) in enumerate(zip(a, b, strict=True)):
                visit(av, bv, f"{path}/{index}")
        elif type(a) is not type(b) or a != b:
            changes.append(ConfigDifference(path=path, left=a, right=b))

    visit(left.model_dump(mode="json"), right.model_dump(mode="json"), "")
    return tuple(changes)


def validate_intervention(
    differences: tuple[ConfigDifference, ...],
    declared_paths: tuple[str, ...],
) -> None:
    """No wildcards or parent paths: every changed leaf must be named exactly."""
    changed = {change.path for change in differences}
    declared = set(declared_paths)
    if len(declared) != len(declared_paths) or changed != declared:
        raise ValueError(
            "Declare exactly the changed JSON Pointer paths; "
            f"undeclared={sorted(changed - declared)}, unchanged={sorted(declared - changed)}"
        )
