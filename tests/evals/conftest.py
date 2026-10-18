"""Eval fixtures: recordings on disk, so a run costs nothing and repeats exactly.

`SIMUFISH_LLM_MODE` decides the mode: `replay_only` (the default here, and what CI
uses) serves only committed fixtures, while `make record` runs the same suite in
`live` mode to refresh them.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.llm.cache import FileCacheStore, ResponseCache
from app.llm.pool import ProviderPool
from app.llm.router import ModelRouter

EVALS = Path(__file__).parent
FIXTURES = EVALS / "fixtures"


def load(relative: str) -> Any:
    return yaml.safe_load((EVALS / relative).read_text())


@pytest.fixture(scope="session")
def settings() -> Settings:
    base = Settings()
    if base.llm_mode == "cache_first":
        # Default to the strict mode: an eval that silently calls a provider is
        # neither free nor reproducible.
        return Settings(llm_mode="replay_only")
    return base


@pytest.fixture(scope="session")
def recording_mode(settings: Settings) -> bool:
    return settings.llm_mode == "live"


@pytest.fixture(scope="session")
def pipeline(settings: Settings) -> Iterator[LLMPipeline]:
    """The real pipeline, with file-backed recordings instead of Postgres."""
    store = FileCacheStore(FIXTURES)
    router = ModelRouter(settings, ProviderPool(settings))
    router._cache = ResponseCache(settings.llm_mode, store)
    yield LLMPipeline(router)


@pytest.fixture(scope="session")
def scorecard() -> Iterator[dict[str, Any]]:
    """Collected results, printed once at the end of the run."""
    card: dict[str, Any] = {}
    yield card
    if not card:
        return
    width = max(len(key) for key in card)
    print("\n" + "=" * (width + 28))
    print("SimuFish eval scorecard".center(width + 28))
    print("=" * (width + 28))
    for key, value in card.items():
        rendered = f"{value:.2f}" if isinstance(value, float) else str(value)
        print(f"  {key.ljust(width)}  {rendered}")
    print("=" * (width + 28))
