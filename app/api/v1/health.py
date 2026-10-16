"""Liveness and readiness probes (mounted at the root, outside /api/v1)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from app.api.deps import DatabaseDep, ModelRegistryDep, SettingsDep
from app.core.logging import get_logger

router = APIRouter(tags=["health"])
_log = get_logger("app.api.health")

ComponentStatus = Literal["ok", "disabled", "error"]


class Component(BaseModel):
    status: ComponentStatus
    detail: str | None = None


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str
    env: str


class ReadyResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    version: str
    components: dict[str, Component]


@router.get("/healthz", response_model=HealthResponse, summary="Liveness probe")
async def healthz(settings: SettingsDep) -> HealthResponse:
    """Process is up. Deliberately checks no dependencies."""
    return HealthResponse(status="ok", version=settings.version, env=settings.app_env)


@router.get("/readyz", response_model=ReadyResponse, summary="Readiness probe")
async def readyz(
    response: Response,
    settings: SettingsDep,
    db: DatabaseDep,
    registry: ModelRegistryDep,
) -> ReadyResponse:
    """Dependencies are reachable: database, model registry, embedding model."""
    components: dict[str, Component] = {}

    try:
        await db.ping()
        components["database"] = Component(status="ok")
    except Exception as exc:
        _log.warning("readiness.database_failed", error=str(exc))
        components["database"] = Component(status="error", detail=type(exc).__name__)

    try:
        components["model_registry"] = Component(
            status="ok", detail=f"{registry.warm()} models declared"
        )
    except Exception as exc:
        components["model_registry"] = Component(status="error", detail=str(exc))

    # Phase 5 loads FastEmbed here; until then the component is honestly 'disabled'.
    components["embeddings"] = (
        Component(status="disabled", detail="enabled in phase 5")
        if not settings.embeddings_enabled
        else Component(status="ok", detail=settings.embedding_model)
    )

    ready = all(c.status != "error" for c in components.values())
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadyResponse(
        status="ready" if ready else "not_ready",
        version=settings.version,
        components=components,
    )
