"""Scenario tools.

Read-only and backed by real rows: the first thing any agent in this project
needs is the scenario it is reasoning about. Phase 4's world builder uses these
to fetch the text it extracts entities from.

Descriptions and field docs are written for the model — they are all it has when
deciding which tool to call and with what.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.agents.tools import Tool, ToolFailure
from app.infra.db import Database
from app.infra.repositories.scenarios import ScenarioRepository

#: Enough for an agent to orient itself without pasting whole documents into context.
_PROMPT_PREVIEW_CHARS = 600


class GetScenarioArgs(BaseModel):
    scenario_id: UUID = Field(description="The scenario's UUID, exactly as it was given to you.")
    include_seed_docs: bool = Field(
        default=False,
        description="Include the full seed documents. They can be long; leave false unless you "
        "need their contents.",
    )


class SearchScenariosArgs(BaseModel):
    query: str = Field(
        min_length=2,
        max_length=120,
        description="Words to look for in scenario titles and prompts. Case-insensitive.",
    )
    limit: int = Field(default=5, ge=1, le=20, description="How many matches to return.")


def scenario_tools(db: Database) -> list[Tool[Any]]:
    """Build the scenario tools against a database handle."""

    async def get_scenario(args: GetScenarioArgs) -> Mapping[str, Any]:
        async with db.session() as session:
            scenario = await ScenarioRepository(session).get(args.scenario_id)
        if scenario is None:
            # Named, not generic: the model should look for the right id rather
            # than retry the same one, which a `tool_error` would invite.
            raise ToolFailure(
                "not_found",
                f"No scenario with id {args.scenario_id}. "
                "Use search_scenarios to find the right id.",
            )
        return {
            "id": str(scenario.id),
            "title": scenario.title,
            "prompt": scenario.prompt,
            "seed_doc_count": scenario.seed_doc_count,
            **({"seed_docs": list(scenario.seed_docs)} if args.include_seed_docs else {}),
        }

    async def search_scenarios(args: SearchScenariosArgs) -> Mapping[str, Any]:
        async with db.session() as session:
            matches = await ScenarioRepository(session).search(args.query, limit=args.limit)
        return {
            "count": len(matches),
            "scenarios": [
                {
                    "id": str(scenario.id),
                    "title": scenario.title,
                    "preview": scenario.prompt[:_PROMPT_PREVIEW_CHARS],
                }
                for scenario in matches
            ],
        }

    return [
        Tool(
            name="get_scenario",
            description=(
                "Fetch one scenario by id: its title, the scenario prompt, and optionally its "
                "seed documents. Use this before reasoning about a scenario you have an id for."
            ),
            args=GetScenarioArgs,
            handler=get_scenario,
        ),
        Tool(
            name="search_scenarios",
            description=(
                "Find scenarios whose title or prompt mentions the given words. Use this when you "
                "have a description but no id. Returns ids and short previews, newest first."
            ),
            args=SearchScenariosArgs,
            handler=search_scenarios,
        ),
    ]
