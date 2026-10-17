"""Settings parsing."""

from __future__ import annotations

import pytest
from app.core.config import Settings
from pydantic import ValidationError


def test_cors_origins_parse_from_comma_separated_string() -> None:
    settings = Settings(cors_origins="http://a.test, http://b.test ,")
    assert settings.cors_origin_list == ["http://a.test", "http://b.test"]


def test_env_prefix_is_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIMUFISH_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("SIMUFISH_EMBEDDINGS_ENABLED", "true")
    settings = Settings()
    assert settings.log_level == "DEBUG"
    assert settings.embeddings_enabled is True


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_env_values_mean_unset(blank: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A documented-but-empty line in .env must not fail validation."""
    monkeypatch.setenv("SIMUFISH_LLM_PROVIDER_OVERRIDE", blank)
    monkeypatch.setenv("SIMUFISH_GOOGLE_API_KEY", blank)
    settings = Settings()
    assert settings.llm_provider_override is None
    assert settings.google_api_key is None


def test_a_real_override_still_validates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIMUFISH_LLM_PROVIDER_OVERRIDE", "ollama")
    assert Settings().llm_provider_override == "ollama"
    monkeypatch.setenv("SIMUFISH_LLM_PROVIDER_OVERRIDE", "openai")
    with pytest.raises(ValidationError):
        Settings()


def test_unknown_env_keys_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIMUFISH_SOMETHING_FROM_PHASE_9", "x")
    assert Settings().app_env in ("local", "ci", "prod")
