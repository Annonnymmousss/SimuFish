"""Instance-shaped contracts for the action union; no schema dumps in prompts."""

import json
from collections.abc import Sequence

from app.agents.structured import output_contract
from app.domain.actions import (
    ACTION_MODELS,
    ActionContext,
    AgentTarget,
    EntityTarget,
    visible_events,
)
from app.domain.world import ActionName


def action_contract(actions: Sequence[ActionName]) -> str:
    shapes = []
    for model in ACTION_MODELS:
        name = model.model_fields["action"].default
        if name not in actions:
            continue
        shape = output_contract(model)
        # Single-value Literals use JSON Schema's const, which the general
        # formatter intentionally does not expand. Tags must be concrete here.
        for field_name, spec in model.model_json_schema()["properties"].items():
            if "const" in spec:
                suffix = "" if field_name == "action" else " (optional)"
                shape = shape.replace(
                    f'"{field_name}": string (optional)',
                    f'"{field_name}": {json.dumps(spec["const"])}{suffix}',
                )
        if name == "wait":
            shape = shape.replace('"citations": [value, ...]', '"citations": []')
        field = model.model_fields.get("target")
        if field is not None:
            kind = (
                "agent"
                if field.annotation is AgentTarget
                else "entity"
                if field.annotation is EntityTarget
                else "event"
            )
            shape = shape.replace(
                '"target": object', f'"target": {{"kind": "{kind}", "id": "a supplied {kind} ID"}}'
            )
        for amount in ("amount", "spend", "new_price"):
            shape = shape.replace(
                f'"{amount}": value',
                f'"{amount}": "100.00" // positive amount, at most two decimals',
            )
        shapes.append(shape)
    return "Choose exactly one object. Always include its action tag.\n\n" + "\n\nOR\n\n".join(
        shapes
    )


def target_catalog(context: ActionContext) -> str:
    return json.dumps(
        {
            "entity": [{"id": item.name, "type": item.type} for item in context.world.entities],
            "agent": [
                {"id": item.agent_id, "archetype": item.archetype}
                for item in context.world.agent_profiles
                if item.agent_id != context.scope.agent_id
            ],
            "event": [
                {"id": item.id, "visibility": item.visibility} for item in visible_events(context)
            ],
        },
        sort_keys=True,
    )
