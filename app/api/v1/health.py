"""Liveness and readiness probes (mounted at the root, outside /api/v1)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from app.api.deps import DatabaseDep, LLMDep, LLMPoolDep, SettingsDep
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
    pool: LLMPoolDep,
    llm: LLMDep,
) -> ReadyResponse:
    """Dependencies are reachable: database, LLM providers, embedding model."""
    components: dict[str, Component] = {}

    try:
        await db.ping()
        components["database"] = Component(status="ok")
    except Exception as exc:
        _log.warning("readiness.database_failed", error=str(exc))
        components["database"] = Component(status="error", detail=type(exc).__name__)

    try:
        models = pool.warm()
        unroutable = pool.unroutable_tasks()
        configured = ", ".join(pool.configured_providers()) or "none"
        override = f", forced to {pool.override}" if pool.override else ""
        components["llm_providers"] = Component(
            status="error" if unroutable else "ok",
            detail=(
                f"missing credentials for: {', '.join(unroutable)}"
                if unroutable
                else f"{models} models, providers: {configured}{override}"
            ),
        )
        # An open circuit is degraded, not dead: failover may still serve calls.
        circuits = llm.router.breakers.snapshot()
        if tripped := [name for name, state in circuits.items() if state != "closed"]:
            components["llm_circuits"] = Component(
                status="disabled", detail=f"open or probing: {', '.join(sorted(tripped))}"
            )
    except Exception as exc:
        components["llm_providers"] = Component(status="error", detail=str(exc))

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
