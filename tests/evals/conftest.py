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
from app.llm.registry import ModelRegistry, ModelSpec, Task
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


#: The model the world-builder evals are recorded against, and therefore the one
#: they replay against: the cache key includes the model, so a replay under a
#: different policy is a cache miss in CI, which has no keys to fall back on.
#:
#: Pinned by **model** rather than by provider, which took one wrong turn to
#: learn: a provider override leaves a task alone when its own model already
#: belongs to that provider, so overriding to `google` cheerfully kept the
#: 20-requests-a-day model the policy already chose.
#:
#: The choice itself took three attempts. `world_build` routes to
#: `gemini-3.8-flash` in production, whose free tier allows 20 requests a day —
#: not enough to record a suite once with a retry. Groq's `gpt-oss-20b` has the
#: quota but is a reasoning model behind an 8,000-token-a-minute limit: it spends
#: its output budget thinking, intermittently returns nothing visible, and one
#: such failure records a scenario with no relations and then scores it.
#: `gemini-3.5-flash-lite` is the same family as production, allows 500 requests
#: a day, lifts the token limit to 250k a minute, and answers without reasoning
#: first — which is what a recording needs.
WORLD_EVAL_MODEL = "gemini-3.5-flash-lite"


class PinnedRegistry(ModelRegistry):
    """The registry with `world_build` pinned to the eval's model.

    Only that task: the base class checks at construction that the judge and the
    persona agent come from different model families, and an override that
    answered every task with one model would break that check while being
    constructed.
    """

    def for_task(self, task: Task) -> ModelSpec:
        return self.get(WORLD_EVAL_MODEL) if task == "world_build" else super().for_task(task)


@pytest.fixture(scope="session")
def world_settings(settings: Settings) -> Settings:
    """The eval's settings. Failover off, so a miss is a miss rather than a
    different model quietly answering and recording under its own key."""
    return settings.model_copy(update={"llm_failover": False})


@pytest.fixture(scope="session")
def world_pipeline(world_settings: Settings) -> Iterator[LLMPipeline]:
    """The pipeline the world-builder evals record and replay through."""
    pool = ProviderPool(world_settings, registry=PinnedRegistry())
    router = ModelRouter(world_settings, pool)
    router._cache = ResponseCache(world_settings.llm_mode, FileCacheStore(FIXTURES))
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
