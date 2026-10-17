"""OpenTelemetry tracing, exported to a self-hosted Langfuse.

Instrument once, choose the backend later: spans follow the OpenTelemetry GenAI
semantic conventions (`gen_ai.*`) plus our own `simufish.*` attributes, and go to
any OTLP endpoint. Langfuse (MIT, self-hosted, unlimited) is the default backend;
LangSmith is a separate, sampled opt-in because its free tier caps at 5k
traces/month.

Naming convention — `simufish.<area>.<operation>`:
    simufish.llm.persona_turn      one routed model call (parent)
    simufish.llm.attempt           one provider call inside it (child)

When tracing is disabled, OpenTelemetry's no-op tracer is used, so instrumented
code paths cost nothing and need no conditionals.
"""

from __future__ import annotations

import base64
import os

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Tracer

from app.core.config import Settings
from app.core.logging import get_logger

_log = get_logger("app.core.tracing")

#: Attribute names. The gen_ai.* ones are the OTel GenAI semantic conventions,
#: which Langfuse understands natively; simufish.* are ours.
GEN_AI_SYSTEM = "gen_ai.system"
GEN_AI_OPERATION = "gen_ai.operation.name"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_RESPONSE_MODEL = "gen_ai.response.model"
GEN_AI_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_FINISH_REASON = "gen_ai.response.finish_reasons"


def langfuse_headers(public_key: str, secret_key: str) -> dict[str, str]:
    """Langfuse authenticates OTLP with HTTP basic auth over the two API keys."""
    token = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
    return {
        "Authorization": f"Basic {token}",
        # Without this header, traces can take minutes to appear in the UI.
        "x-langfuse-ingestion-version": "4",
    }


def configure_tracing(settings: Settings) -> bool:
    """Set up the tracer provider and the LangSmith env vars. Returns True if exporting."""
    _configure_langsmith(settings)

    if not settings.otel_enabled:
        return False
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        _log.warning("tracing.disabled", reason="langfuse keys missing")
        return False

    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": "simufish",
                "service.version": settings.version,
                "deployment.environment.name": settings.app_env,
            }
        )
    )
    provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(
                endpoint=f"{settings.langfuse_host.rstrip('/')}/api/public/otel/v1/traces",
                headers=langfuse_headers(
                    settings.langfuse_public_key, settings.langfuse_secret_key
                ),
            )
        )
    )
    trace.set_tracer_provider(provider)
    _log.info("tracing.enabled", backend="langfuse", host=settings.langfuse_host)
    return True


def _configure_langsmith(settings: Settings) -> None:
    """LangSmith reads its configuration from the environment; sample to stay free."""
    if not (settings.langsmith_enabled and settings.langsmith_api_key):
        os.environ["LANGSMITH_TRACING"] = "false"
        return
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_API_KEY"] = settings.langsmith_api_key
    os.environ["LANGSMITH_PROJECT"] = settings.langsmith_project
    os.environ["LANGSMITH_TRACING_SAMPLING_RATE"] = str(settings.langsmith_sampling_rate)
    _log.info(
        "tracing.langsmith_enabled",
        project=settings.langsmith_project,
        sampling_rate=settings.langsmith_sampling_rate,
    )


def get_tracer(name: str) -> Tracer:
    """A tracer that is a no-op unless `configure_tracing` installed a provider."""
    return trace.get_tracer(name)


def shutdown_tracing() -> None:
    """Flush buffered spans at shutdown so the last trace is not lost."""
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        provider.shutdown()
