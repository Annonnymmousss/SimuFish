"""One real call per configured provider — proves the adapters work end to end.

Deliberately not a test: it costs free-tier quota and needs network, so it is
run by hand (`make llm-smoke`). Everything it exercises offline is covered by
tests/unit/test_llm_providers.py.

    uv run python -m scripts.llm_smoke                 # every configured provider
    uv run python -m scripts.llm_smoke qwen3:8b        # specific model(s)
"""

from __future__ import annotations

import asyncio
import sys

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.llm.base import ChatMessage, ChatRequest
from app.llm.errors import LLMError, ProviderUnavailableError
from app.llm.pool import ProviderPool
from app.llm.registry import PROVIDER_DEFAULTS
from app.llm.router import ModelRouter

PROMPT = ChatRequest(
    messages=(
        ChatMessage(role="system", content="Answer in at most four words."),
        ChatMessage(role="user", content="What is agent memory for?"),
    ),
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

    targets = models or [PROVIDER_DEFAULTS[p] for p in pool.configured_providers()]
    print(f"mode={settings.llm_mode} override={settings.llm_provider_override or '-'}")
    failures = 0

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

    # One routed call: proves admission control, retries, breakers and the route
    # audit trail work against a live provider, not just in tests.
    router = ModelRouter(settings, pool)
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
            f"route={path}"
        )

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
