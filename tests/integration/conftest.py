"""Integration fixtures: a throwaway, migration-built test database."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import asyncpg
import pytest
from app.agents.graph.checkpointer import setup_checkpointer
from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
TABLES = (
    "scenarios",
    "llm_daily_usage",
    "llm_cache",
    "token_ledger",
    "tool_calls",
    # LangGraph's own tables: truncated here so one test's threads cannot be seen
    # by another, but created by `setup_checkpointer`, not by our migrations.
    "checkpoints",
    "checkpoint_writes",
    "checkpoint_blobs",
)


def _dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


@pytest.fixture(scope="session")
def settings() -> Settings:
    """Explicit about everything, so an ambient .env cannot change the outcome.

    Credentials are blanked and every task is forced onto the local provider:
    the API surface under test never calls a model, and readiness is then
    deterministic in CI and on a laptop alike.
    """
    base = Settings()
    return Settings(
        database_url=base.test_database_url,
        app_env="ci",
        log_json=True,
        embeddings_enabled=False,
        google_api_key=None,
        groq_api_key=None,
        llm_provider_override="ollama",
    )


@pytest.fixture(scope="session")
def database(settings: Settings) -> Iterator[Settings]:
    """Bring the test schema up, both halves of it, and tear ours down afterwards.

    `make migrate` runs Alembic *and* `setup_checkpointer`, because our
    migrations own our tables and LangGraph owns its own. The same is true here:
    anything that suspends a graph needs the checkpoint tables, and so does the
    truncation below.
    """

    async def ping() -> None:
        conn = await asyncpg.connect(_dsn(settings.database_url))
        await conn.close()

    try:
        asyncio.run(ping())
    except Exception as exc:  # pragma: no cover - local convenience
        pytest.skip(f"test database unavailable ({type(exc).__name__}): run `make up` first")

    env = {**os.environ, "ALEMBIC_DATABASE_URL": settings.database_url}
    subprocess.run(["alembic", "upgrade", "head"], cwd=ROOT, env=env, check=True)
    asyncio.run(setup_checkpointer(settings))
    yield settings
    subprocess.run(["alembic", "downgrade", "base"], cwd=ROOT, env=env, check=True)


@pytest.fixture(autouse=True)
def clean_tables(database: Settings) -> Iterator[None]:
    yield

    async def truncate() -> None:
        conn = await asyncpg.connect(_dsn(database.database_url))
        try:
            await conn.execute(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE")
        finally:
            await conn.close()

    asyncio.run(truncate())


@pytest.fixture
def client(database: Settings) -> Iterator[TestClient]:
    """TestClient runs the real lifespan, so app.state is wired exactly as in prod."""
    with TestClient(create_app(database)) as test_client:
        yield test_client
