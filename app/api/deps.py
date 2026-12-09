"""Dependency injection wiring."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.middleware import LLMPipeline
from app.core.config import Settings, get_settings
from app.core.errors import DependencyUnavailableError
from app.infra.db import Database
from app.infra.repositories.scenarios import ScenarioRepository
from app.infra.repositories.worlds import WorldRepository
from app.llm.pool import ProviderPool
from app.memory.embeddings import Embedder
from app.memory.rerank import Reranker
from app.services.runs import RunService
from app.services.scenarios import ScenarioService
from app.services.stream import RunStreamService
from app.services.world_build import WorldBuildService
from app.services.worlds import WorldService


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


def get_llm(request: Request) -> LLMPipeline:
    """The LLM entry point: middleware first, router underneath.

    There is deliberately no dependency handing out the bare router. Reach it via
    `pipeline.router` when you need the ledger, budget or breakers.
    """
    pipeline = getattr(request.app.state, "llm", None)
    if pipeline is None:  # pragma: no cover
        raise DependencyUnavailableError("LLM pipeline is not initialised.")
    return pipeline


def get_embedder(request: Request) -> Embedder | None:
    """The embedding model, or `None` when there is not one.

    Optional on purpose: it may be switched off, and it may simply have failed to
    load on a machine with no network. Callers degrade — resolution folds names
    without it — so the dependency hands back the honest answer rather than a 503.
    """
    embedder = getattr(request.app.state, "embedder", None)
    return embedder if isinstance(embedder, Embedder) else None


def get_reranker(request: Request) -> Reranker | None:
    """The cross-encoder, or `None` when it failed to load (retrieval keeps the
    order its cheap stage produced, as the agents themselves do)."""
    return getattr(request.app.state, "reranker", None)


async def get_session(
    db: Annotated[Database, Depends(get_db)],
) -> AsyncIterator[AsyncSession]:
    async with db.session() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
DatabaseDep = Annotated[Database, Depends(get_db)]
LLMPoolDep = Annotated[ProviderPool, Depends(get_llm_pool)]
LLMDep = Annotated[LLMPipeline, Depends(get_llm)]
EmbedderDep = Annotated[Embedder | None, Depends(get_embedder)]
RerankerDep = Annotated[Reranker | None, Depends(get_reranker)]


def get_world_build_service(request: Request) -> WorldBuildService:
    """Built once, at startup: it owns a compiled graph and a checkpointer pool,
    neither of which has any per-request state to carry."""
    service = getattr(request.app.state, "world_build", None)
    if service is None:  # pragma: no cover
        raise DependencyUnavailableError("World build service is not initialised.")
    return service


def get_scenario_service(session: SessionDep) -> ScenarioService:
    return ScenarioService(ScenarioRepository(session))


ScenarioServiceDep = Annotated[ScenarioService, Depends(get_scenario_service)]


def get_world_service(
    session: SessionDep, builds: Annotated[WorldBuildService, Depends(get_world_build_service)]
) -> WorldService:
    """Per request, because it writes: the repository needs this request's session.

    It composes the build service rather than replacing it — approval has to resume
    the graph's interrupt, and only one component knows how.
    """
    return WorldService(WorldRepository(session), builds)


WorldServiceDep = Annotated[WorldService, Depends(get_world_service)]
WorldBuildServiceDep = Annotated[WorldBuildService, Depends(get_world_build_service)]


def get_run_stream_service(request: Request) -> RunStreamService:
    service = getattr(request.app.state, "run_stream", None)
    if not isinstance(service, RunStreamService):
        raise DependencyUnavailableError("Run streaming is not initialised.")
    return service


RunStreamDep = Annotated[RunStreamService, Depends(get_run_stream_service)]


def get_run_service(request: Request) -> RunService:
    service = getattr(request.app.state, "runs", None)
    if not isinstance(service, RunService):
        raise DependencyUnavailableError("Run execution is not initialised.")
    return service


RunServiceDep = Annotated[RunService, Depends(get_run_service)]
