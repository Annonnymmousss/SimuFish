"""One real call per configured provider, then one through the router.

Deliberately not a test: it costs free-tier quota and needs network, so it is run
by hand (`make llm-smoke`). Everything it exercises offline is covered by
tests/unit/test_llm_providers.py and tests/unit/test_llm_router.py.

Uses the same stores as the application, so it also verifies the persisted daily
counters and the response cache:

    SIMUFISH_LLM_MODE=live       make llm-smoke   # call and record
    SIMUFISH_LLM_MODE=replay_only make llm-smoke  # replay, zero network
    uv run python -m scripts.llm_smoke qwen3:8b   # specific model(s)
"""

from __future__ import annotations

import asyncio
import sys

from app.agents.prompts import PromptRegistry
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.infra.db import Database
from app.infra.repositories.llm_cache import PostgresCacheStore
from app.infra.repositories.llm_usage import PostgresDailyCounters
from app.llm.base import ChatMessage, ChatRequest
from app.llm.errors import LLMError, ProviderUnavailableError
from app.llm.limits import RateLimiter
from app.llm.pool import ProviderPool
from app.llm.registry import PROVIDER_DEFAULTS
from app.llm.router import ModelRouter

_PROMPT = PromptRegistry().render("smoke.ping", question="What is agent memory for?")

PROMPT = ChatRequest(
    messages=(ChatMessage(role="user", content=_PROMPT.text),),
    prompt_version=_PROMPT.version,
    temperature=0.0,
    # Generous on purpose: reasoning models spend output budget on thinking
    # before emitting a single visible token.
    max_output_tokens=512,
    seed=7,
    timeout_s=45,
)


async def main(models: list[str]) -> int:
    settings = get_settings()
    configure_logging(settings)
    pool = ProviderPool(settings)
    pool.warm()

    db = Database(settings.database_url, pool_size=2, max_overflow=0)
    router = ModelRouter(
        settings,
        pool,
        limiter=RateLimiter(counters=PostgresDailyCounters(db)),
        cache_store=PostgresCacheStore(db),
    )

    targets = models or [PROVIDER_DEFAULTS[p] for p in pool.configured_providers()]
    print(f"mode={settings.llm_mode} override={settings.llm_provider_override or '-'}")
    failures = 0

    # The direct provider checks bypass the cache by design, so they are skipped
    # in the one mode that promises never to touch the network.
    if not router.cache.may_call_provider:
        print("- provider checks         skipped (replay_only must not reach a provider)")
        targets = []

    for name in targets:
        try:
            provider = pool.provider(name)
            response = await provider.complete(PROMPT)
        except LLMError as exc:
            # A local Ollama that is not running is an absent optional fallback,
            # not a broken adapter.
            optional = isinstance(exc, ProviderUnavailableError) and exc.provider == "ollama"
            failures += 0 if optional else 1
            mark = "-" if optional else "x"
            print(
                f"{mark} {name:<22} {exc.code:<24} retryable={exc.retryable} :: {exc.message}",
                file=sys.stderr if not optional else sys.stdout,
            )
            continue

        usage = response.usage
        cost = provider.spec.notional_cost_usd(usage.input_tokens, usage.output_tokens)
        print(
            f"ok {name:<21} {response.latency_ms:>8.0f}ms  "
            f"in={usage.input_tokens:<5} out={usage.output_tokens:<5}"
            f"{' (est)' if usage.estimated else '      '}  "
            f"${cost:.6f} notional  finish={response.finish_reason} :: {response.text.strip()[:60]}"
        )

    # One routed call: proves admission control, retries, breakers, the cache and
    # the route audit trail work against the real stores, not just in tests.
    try:
        routed = await router.complete("persona_turn", PROMPT)
    except LLMError as exc:
        failures += 1
        print(f"x router                 {exc.code} :: {exc.message}", file=sys.stderr)
    else:
        path = " -> ".join(
            f"{step['model']}:{step['outcome']}"
            for step in routed.metadata["route"]  # type: ignore[union-attr]
        )
        print(
            f"ok router                {routed.latency_ms:>8.0f}ms  "
            f"attempts={routed.metadata['attempts']} priority={routed.metadata['priority']}  "
            f"cached={routed.metadata.get('cache_hit', False)}  route={path}"
        )

    await db.dispose()
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
