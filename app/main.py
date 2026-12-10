"""Application factory and lifespan."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from app.agents.graph.checkpointer import pooled_checkpointer
from app.agents.middleware import DEFAULT_MIDDLEWARE, LLMPipeline, sample_payloads
from app.api.exception_handlers import register_exception_handlers
from app.api.limits import BodySizeLimitMiddleware
from app.api.security import API_KEY_HEADER, WriteKeyMiddleware, api_key_scheme
from app.api.v1.health import router as health_router
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware
from app.core.tracing import configure_tracing, shutdown_tracing
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.infra.repositories.embedding_cache import PostgresEmbeddingCache
from app.infra.repositories.llm_cache import PostgresCacheStore
from app.infra.repositories.llm_ledger import PostgresLedger
from app.infra.repositories.llm_usage import PostgresDailyCounters
from app.llm.limits import RateLimiter
from app.llm.pool import ProviderPool
from app.llm.router import ModelRouter
from app.memory.embeddings import build_embedder
from app.memory.rerank import build_reranker
from app.services.broadcast import BroadcastService
from app.services.deliberation import DeliberationService
from app.services.memory import MemoryService
from app.services.personas import ScopedPersonaMemory
from app.services.runs import RunService
from app.services.semantic import SemanticMemoryService
from app.services.stream import RunStreamService
from app.services.world_build import WorldBuildService

_log = get_logger("app.main")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    tracing_enabled = configure_tracing(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resources = AsyncExitStack()
        app.state.settings = settings
        app.state.db = Database(
            settings.database_url,
            echo=settings.db_echo,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
        )
        app.state.llm_pool = ProviderPool(settings)
        # Only the pipeline is published: a raw router on app.state would be an
        # unprotected handle, and someone would eventually reach for it and send
        # an unscrubbed, unbounded prompt.
        router = ModelRouter(
            settings,
            app.state.llm_pool,
            # Daily quotas live in Postgres so a restart cannot hand us a fresh
            # allowance the provider will not honour.
            limiter=RateLimiter(counters=PostgresDailyCounters(app.state.db)),
            # Recorded responses make replay_only runs free and reproducible.
            cache_store=PostgresCacheStore(app.state.db),
            # Cost accounting and per-run budgets survive a restart.
            ledger=PostgresLedger(app.state.db),
        )
        app.state.llm = LLMPipeline(
            router,
            # Innermost, so a sampled payload is exactly what reached the router.
            [
                *DEFAULT_MIDDLEWARE,
                sample_payloads(
                    settings.log_payload_sample_rate, max_chars=settings.log_payload_max_chars
                ),
            ],
        )
        # A build suspends on a human and may be resumed by a different process,
        # so its progress lives in Postgres, not in this one's memory.
        app.state.checkpointer = await resources.enter_async_context(pooled_checkpointer(settings))
        # Loaded here rather than on first use: a 70 MB download in the middle of
        # a graph looks exactly like a hung node.
        # Vectors are cached by content hash, so a replayed round and a second
        # run of the same scenario embed nothing twice.
        app.state.embedder = await build_embedder(
            settings, cache=PostgresEmbeddingCache(app.state.db)
        )
        # Warmed here for the same reason as the embedder: an 80 MB download in
        # the middle of a round looks exactly like a hung node. A failure is
        # logged and the handle is left as None, so retrieval falls back to the
        # order its cheap stage produced.
        app.state.reranker = await build_reranker(settings)
        app.state.world_build = WorldBuildService(
            app.state.llm,
            app.state.checkpointer,
            settings=settings,
            embedder=app.state.embedder,
        )
        app.state.semantic_memory = SemanticMemoryService(
            app.state.db, app.state.llm, embedder=app.state.embedder
        )
        app.state.memory = MemoryService(app.state.db, app.state.llm, embedder=app.state.embedder)
        app.state.run_events = RunEventBus()
        app.state.run_stream = RunStreamService(app.state.db, app.state.run_events)
        app.state.runs = RunService(
            app.state.db,
            app.state.llm,
            DeliberationService(
                app.state.llm,
                lambda scope: ScopedPersonaMemory(
                    app.state.db,
                    app.state.llm,
                    app.state.embedder,
                    scope,
                    reranker=app.state.reranker,
                ),
            ),
            BroadcastService(app.state.db, app.state.llm, app.state.memory),
            app.state.checkpointer,
            bus=app.state.run_events,
            semantic=app.state.semantic_memory,
            memory_runtime={
                "embedding_model": getattr(app.state.embedder, "model", None),
                "reranker_model": getattr(app.state.reranker, "model", None),
                "retrieval": "hybrid" if app.state.embedder is not None else "degraded_recency",
            },
        )
        _log.info(
            "app.startup",
            env=settings.app_env,
            version=settings.version,
            models=app.state.llm_pool.warm(),
            providers=app.state.llm_pool.configured_providers(),
            provider_override=settings.llm_provider_override,
            max_attempts=settings.llm_max_attempts,
            failover=settings.llm_failover,
            run_token_ceiling=settings.run_token_ceiling,
            middleware=list(app.state.llm.middleware_names),
            llm_mode=settings.llm_mode,
            embeddings=getattr(app.state.embedder, "model", None),
            reranker=getattr(app.state.reranker, "model", None),
            tracing=tracing_enabled,
        )
        if settings.resume_runs_on_boot:
            await app.state.runs.resume_interrupted()
        try:
            yield
        finally:
            await app.state.runs.close(grace=settings.run_shutdown_grace_seconds)
            app.state.run_events.close()
            await resources.aclose()
            await app.state.db.dispose()
            shutdown_tracing()
            _log.info("app.shutdown")

    app = FastAPI(
        title=settings.project_name,
        version=settings.version,
        summary="Multi-agent scenario simulator with a persistent memory layer.",
        lifespan=lifespan,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )

    # Added innermost first. Outermost to innermost: CORS (so a browser can read
    # every error), request context (so errors carry a request id), the write-key
    # check (before anything reads the body), then the size cap.
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=settings.max_body_bytes,
        max_bundle_bytes=settings.max_bundle_bytes,
    )
    app.add_middleware(WriteKeyMiddleware, api_key=settings.api_key, prefix=settings.api_v1_prefix)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        # An allowlist from config. No credentials: the API uses no cookies, and
        # the write key travels in a header the browser only sends when told to.
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", API_KEY_HEADER, "X-Request-ID", "Last-Event-ID"],
        expose_headers=["X-Request-ID"],
        max_age=600,
    )

    register_exception_handlers(app)
    if tracing_enabled:
        # Request spans become the parent of the LLM spans beneath them.
        FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz")
    app.include_router(health_router)
    app.include_router(
        api_router, prefix=settings.api_v1_prefix, dependencies=[Depends(api_key_scheme)]
    )
    return app


app = create_app()
