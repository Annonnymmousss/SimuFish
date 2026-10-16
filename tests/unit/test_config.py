"""Settings parsing."""

from __future__ import annotations

import pytest
from app.core.config import Settings


def test_cors_origins_parse_from_comma_separated_string() -> None:
    settings = Settings(cors_origins="http://a.test, http://b.test ,")
    assert settings.cors_origin_list == ["http://a.test", "http://b.test"]


def test_env_prefix_is_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIMUFISH_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("SIMUFISH_EMBEDDINGS_ENABLED", "true")
    settings = Settings()
    assert settings.log_level == "DEBUG"
    assert settings.embeddings_enabled is True


def test_unknown_env_keys_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIMUFISH_SOMETHING_FROM_PHASE_9", "x")
    assert Settings().app_env in ("local", "ci", "prod")
