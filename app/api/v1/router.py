"""Aggregates the v1 routers."""

from fastapi import APIRouter

from app.api.v1 import agents, builds, runs, scenarios, worlds

api_router = APIRouter()
api_router.include_router(scenarios.router)
api_router.include_router(builds.router)
api_router.include_router(worlds.router)
api_router.include_router(runs.router)
api_router.include_router(agents.router)
