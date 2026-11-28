"""Recorded persona reflection plans still use scoped, audited Postgres tools."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from app.agents.core_memory import update_core
from app.agents.middleware import LLMPipeline
from app.agents.tools import ToolBelt
from app.agents.tools.core_memory import core_memory_tools
from app.core.config import Settings
from app.domain.memory import Memory, MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.infra.repositories.tool_calls import PostgresToolCallLog
from app.llm.budget import call_context
from app.llm.cache import FileCacheStore
from app.llm.pool import ProviderPool
from app.llm.router import ModelRouter
from scripts.eval_personas import RECORDINGS, manifest
from sqlalchemy import text


async def test_recorded_population_core_edits_persist_and_replay_once(
    database: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = json.loads(
        await asyncio.to_thread(Path("docs/results/persona-core-planning.json").read_text)
    )
    assert plans["manifest"] == manifest()
    assert len(plans["core_plans"]) == 10
    settings = database.model_copy(
        update={"llm_mode": "replay_only", "llm_failover": False, "llm_provider_override": None}
    )

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("recorded core planning must never construct a provider")

    monkeypatch.setattr(ProviderPool, "provider", forbidden)
    pipeline = LLMPipeline(
        ModelRouter(settings, ProviderPool(settings), cache_store=FileCacheStore(RECORDINGS))
    )
    db = Database(database.database_url, pool_size=4, max_overflow=0)
    run_id = uuid4()
    try:
        for agent_id, plan in plans["core_plans"].items():
            scope = MemoryScope(run_id=run_id, agent_id=agent_id)
            reflections = [
                Memory.model_validate(m).model_copy(update={"run_id": run_id})
                for m in plan["reflections"]
            ]
            async with db.session() as session:
                repository = MemoryRepository(session, scope)
                before = await repository.write_core_memory(plan["before"], at_round=3)
                await repository.add(reflections)
                await session.commit()
            belt = ToolBelt(tools=core_memory_tools(db), log=PostgresToolCallLog(db), db=db)
            with call_context(run_id=run_id, agent_id=agent_id, round=4):
                result = await update_core(
                    pipeline, core=before, reflections=reflections, belt=belt
                )
                replay = await update_core(
                    pipeline, core=before, reflections=reflections, belt=belt
                )
            assert replay == result
            if plan["edit"] and plan["edit"]["operation"] != "keep":
                assert result is not None and result.ok
            else:
                assert result is None
            async with db.session() as session:
                stored = await MemoryRepository(session, scope).core_memory()
                count = await session.scalar(
                    text(
                        "SELECT count(*) FROM tool_calls WHERE run_id = :run AND agent_id = :agent"
                    ),
                    {"run": run_id, "agent": agent_id},
                )
            assert stored.block == plan["after"]
            assert count == int(result is not None), "replay must not append or audit twice"
    finally:
        await db.dispose()
