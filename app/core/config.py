"""Typed settings. Every value comes from the environment with a `SIMUFISH_` prefix."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["local", "ci", "prod"]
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
    # Comma-separated. Kept a plain string because pydantic-settings JSON-parses
    # complex types from env, which makes bare comma lists a footgun.
    cors_origins: str = "http://localhost:3000"

    # --- database ------------------------------------------------------------
    database_url: str = _DEFAULT_DB
    test_database_url: str = _DEFAULT_TEST_DB
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=50)
    db_echo: bool = False

    # --- auth [phase 14] -----------------------------------------------------
    api_key: str | None = None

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
    run_token_ceiling: int = Field(default=500_000, ge=1_000)

    # --- embeddings [phase 5] ------------------------------------------------
    embeddings_enabled: bool = False
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384

    # --- observability [phase 1] --------------------------------------------
    otel_enabled: bool = False
    langfuse_host: str = "http://localhost:3001"
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langsmith_enabled: bool = False
    langsmith_api_key: str | None = None
    langsmith_project: str = "simufish"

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
