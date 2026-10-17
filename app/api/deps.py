"""Dependency injection wiring."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import DependencyUnavailableError
from app.infra.db import Database
from app.infra.repositories.scenarios import ScenarioRepository
from app.llm.pool import ProviderPool
from app.llm.router import ModelRouter
from app.services.scenarios import ScenarioService


def get_app_settings(request: Request) -> Settings:
    """Settings for THIS app instance.

    `get_settings()` is a process-wide cache; tests (and any future multi-app
    setup) create an app with explicit settings, so the request's app is the
    authoritative source.
    """
    settings = getattr(request.app.state, "settings", None)
    return settings if isinstance(settings, Settings) else get_settings()


def get_db(request: Request) -> Database:
    db = getattr(request.app.state, "db", None)
    if db is None:  # pragma: no cover - only reachable if lifespan did not run
        raise DependencyUnavailableError("Database is not initialised.")
    return db


def get_llm_pool(request: Request) -> ProviderPool:
    pool = getattr(request.app.state, "llm_pool", None)
    if pool is None:  # pragma: no cover
        raise DependencyUnavailableError("LLM provider pool is not initialised.")
    return pool


def get_llm_router(request: Request) -> ModelRouter:
    pool = getattr(request.app.state, "llm_router", None)
    if pool is None:  # pragma: no cover
        raise DependencyUnavailableError("LLM router is not initialised.")
    return pool


async def get_session(
    db: Annotated[Database, Depends(get_db)],
) -> AsyncIterator[AsyncSession]:
    async with db.session() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
DatabaseDep = Annotated[Database, Depends(get_db)]
LLMPoolDep = Annotated[ProviderPool, Depends(get_llm_pool)]
LLMRouterDep = Annotated[ModelRouter, Depends(get_llm_router)]


def get_scenario_service(session: SessionDep) -> ScenarioService:
    return ScenarioService(ScenarioRepository(session))


ScenarioServiceDep = Annotated[ScenarioService, Depends(get_scenario_service)]
