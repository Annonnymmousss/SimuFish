"""Typed settings. Every value comes from the environment with a `SIMUFISH_` prefix."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["local", "ci", "prod"]
#: When a graph's progress is written. See app/agents/graph/checkpointer.py.
Durability = Literal["sync", "async", "exit"]
LLMMode = Literal["live", "cache_first", "replay_only"]
Provider = Literal["google", "groq", "ollama"]

_DEFAULT_DB = "postgresql+asyncpg://simufish:simufish@localhost:5433/simufish"
_DEFAULT_TEST_DB = "postgresql+asyncpg://simufish:simufish@localhost:5433/simufish_test"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SIMUFISH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- app -----------------------------------------------------------------
    project_name: str = "SimuFish API"
    version: str = "0.1.0"
    api_v1_prefix: str = "/api/v1"
    app_env: AppEnv = "local"
    log_level: str = "INFO"
    log_json: bool = False
    #: Fraction of model calls whose (already scrubbed) prompt and reply are
    #: logged, truncated. 0 in every environment unless debugging a prompt.
    log_payload_sample_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    log_payload_max_chars: int = Field(default=2_000, ge=100, le=50_000)
    #: How long shutdown waits for in-flight runs to pause at a checkpoint.
    run_shutdown_grace_seconds: float = Field(default=20.0, ge=0.0, le=300.0)
    #: Relaunch runs a stopped process left behind. Off by default so a test or
    #: a one-off script never resumes (and spends quota on) somebody's run;
    #: the Compose stack turns it on.
    resume_runs_on_boot: bool = False
    # Comma-separated. Kept a plain string because pydantic-settings JSON-parses
    # complex types from env, which makes bare comma lists a footgun.
    cors_origins: str = "http://localhost:3000"

    # --- database ------------------------------------------------------------
    database_url: str = _DEFAULT_DB
    test_database_url: str = _DEFAULT_TEST_DB
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=50)
    db_echo: bool = False
    #: `sync` for runs (a lost round costs quota), `async` or `exit` for dev loops.
    graph_durability: Durability = "sync"

    # --- auth & limits [phase 14] ------------------------------------------
    #: Required on every non-GET request when set (header `X-API-Key`). Unset
    #: means writes are open, which only `local` and `ci` allow.
    api_key: str | None = None
    #: Largest request body accepted, bundle import aside. A valid scenario is
    #: at most ~110k characters, so 1 MiB leaves headroom without inviting abuse.
    max_body_bytes: int = Field(default=1_048_576, ge=1_024, le=104_857_600)
    #: Run-bundle import only; a 101-round run with checkpoints is ~19 MB.
    max_bundle_bytes: int = Field(default=67_108_864, ge=1_024, le=1_073_741_824)

    # --- llm [phase 1] -------------------------------------------------------
    google_api_key: str | None = None
    groq_api_key: str | None = None
    ollama_base_url: str = "http://localhost:11434"
    default_model: str = "gemini-3.5-flash-lite"
    llm_mode: LLMMode = "cache_first"
    #: Forces every task onto one provider (e.g. "ollama" to iterate on prompts
    #: without spending free-tier quota). One env var moves the whole app.
    llm_provider_override: Provider | None = None
    llm_request_timeout_s: float = Field(default=60.0, gt=0, le=600)
    #: Retries (full-jitter backoff) and circuit breakers. Defaults are tuned for
    #: free tiers: few attempts, generous cooldowns, fail over rather than hammer.
    llm_max_attempts: int = Field(default=4, ge=1, le=10)
    llm_backoff_base_s: float = Field(default=0.5, gt=0)
    llm_backoff_max_s: float = Field(default=30.0, gt=0)
    llm_breaker_failures: int = Field(default=4, ge=1)
    llm_provider_breaker_failures: int = Field(default=8, ge=1)
    llm_breaker_cooldown_s: float = Field(default=30.0, gt=0)
    llm_failover: bool = True
    run_token_ceiling: int = Field(default=500_000, ge=1_000)
    #: Fraction of the ceiling at which a run logs a single warning.
    run_token_warn_fraction: float = Field(default=0.8, gt=0, le=1)

    # --- embeddings [phase 4.3 onward] ---------------------------------------
    #: On by default: entity resolution uses it, and the model is local, so there
    #: is no quota to protect. The first load fetches ~70 MB and caches it; if that
    #: cannot happen the embedder reports unavailable and callers degrade rather
    #: than failing, which is why this can default to on at all.
    embeddings_enabled: bool = True
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    #: Cross-encoder reranking (phase 6.4). On by default and failing soft, like
    #: embeddings: a machine that cannot fetch the 80 MB model still retrieves,
    #: with the shortlist in the order the cheap stage produced.
    rerank_enabled: bool = True
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    #: Cosine above which two entity names that already share their words and type
    #: are one entity. Measured rather than chosen; see `app/agents/resolution.py`.
    entity_merge_threshold: float = Field(default=0.75, ge=0.0, le=1.0)

    # --- observability [phase 1] --------------------------------------------
    otel_enabled: bool = False
    langfuse_host: str = "http://localhost:3001"
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langsmith_enabled: bool = False
    langsmith_api_key: str | None = None
    langsmith_project: str = "simufish"
    #: LangSmith's free tier allows 5k traces a month, so sample rather than
    #: sending everything. Langfuse is self-hosted and takes the full stream.
    langsmith_sampling_rate: float = Field(default=0.1, ge=0.0, le=1.0)

    @field_validator(
        "llm_provider_override",
        "api_key",
        "google_api_key",
        "groq_api_key",
        "langfuse_public_key",
        "langfuse_secret_key",
        "langsmith_api_key",
        mode="before",
    )
    @classmethod
    def _blank_means_unset(cls, value: object) -> object:
        """A key present but empty in .env means "not set", not "the empty string".

        Without this, a documented-but-blank line like `SIMUFISH_LLM_PROVIDER_OVERRIDE=`
        fails validation at startup instead of selecting the default.
        """
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _production_is_locked(self) -> Self:
        """Refuse to start a production API that anyone could spend quota through."""
        if self.app_env != "prod":
            return self
        if self.api_key is None or len(self.api_key) < 24:
            raise ValueError("app_env=prod requires SIMUFISH_API_KEY of at least 24 characters")
        if "*" in self.cors_origin_list:
            raise ValueError("app_env=prod requires an explicit CORS origin allowlist, not *")
        if self.max_bundle_bytes < self.max_body_bytes:
            raise ValueError("max_bundle_bytes must not be smaller than max_body_bytes")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_local(self) -> bool:
        return self.app_env == "local"


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance. Call `get_settings.cache_clear()` in tests."""
    return Settings()
