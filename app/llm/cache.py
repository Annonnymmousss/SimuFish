"""Response cache and deterministic replay.

Three modes, set by `SIMUFISH_LLM_MODE`:

  * ``live``        — always call the provider, record the result
  * ``cache_first`` — serve a recorded response when one exists, otherwise call
  * ``replay_only`` — serve only from the cache; a miss is an error

`replay_only` is what makes the test suite and the Phase 8 evals free and
reproducible: CI never reaches a provider, and the same inputs always produce the
same bytes. `make record` re-records intentionally.

A cache hit deliberately bypasses rate-limit admission and circuit breakers — it
costs the provider nothing, so it must not consume a free-tier quota.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Protocol

from app.core.config import LLMMode
from app.core.logging import get_logger
from app.llm.base import ChatRequest, ChatResponse, Usage
from app.llm.errors import CacheMissError
from app.llm.registry import ModelSpec

_log = get_logger("app.llm.cache")


class CacheStore(Protocol):
    """Persistence for recorded responses."""

    async def get(self, key: str) -> dict[str, Any] | None: ...

    async def put(self, key: str, payload: dict[str, Any]) -> None: ...


class InMemoryCacheStore:
    """Default store: used by tests and by `make record` dry-runs."""

    def __init__(self) -> None:
        self.entries: dict[str, dict[str, Any]] = {}

    async def get(self, key: str) -> dict[str, Any] | None:
        return self.entries.get(key)

    async def put(self, key: str, payload: dict[str, Any]) -> None:
        self.entries[key] = payload


class FileCacheStore:
    """Recordings as files, so they can be committed and replayed anywhere.

    The Postgres store is per machine: CI starts with an empty database, so a
    `replay_only` eval there would miss every key. Fixtures on disk are what make
    "evals cost zero tokens" true off this laptop as well as on it.

    One file per key, named by the key, so a re-recording shows up as a readable
    diff rather than a blob rewrite.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def _path(self, key: str) -> Path:
        return self._directory / f"{key[:16]}.json"

    async def get(self, key: str) -> dict[str, Any] | None:
        path = self._path(key)
        if not path.is_file():
            return None
        payload = json.loads(path.read_text())
        # The filename is a prefix, so confirm the full key before trusting it.
        return payload["response"] if payload.get("key") == key else None

    async def put(self, key: str, payload: dict[str, Any]) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        self._path(key).write_text(
            json.dumps({"key": key, "response": payload}, indent=2, sort_keys=True) + "\n"
        )

    def count(self) -> int:
        return len(list(self._directory.glob("*.json"))) if self._directory.is_dir() else 0


def cache_key(spec: ModelSpec, request: ChatRequest) -> str:
    """SHA-256 over everything that can change the answer.

    The sampling parameters are reconciled against the model first, so a
    temperature a fixed-sampling model ignores cannot fragment the cache into
    entries that would all have produced the same response.
    """
    sampling = request.sampling.for_spec(spec)
    canonical = json.dumps(
        {
            "model": spec.name,
            "messages": [[m.role, m.content] for m in request.messages],
            "temperature": sampling.temperature,
            "max_output_tokens": sampling.max_output_tokens,
            "seed": sampling.seed,
            "prompt_version": request.prompt_version,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class ResponseCache:
    """Mode-aware cache in front of the providers.

    With no store, caching is disabled whatever the mode: unit tests build routers
    without one and must keep reaching their stub providers.
    """

    def __init__(self, mode: LLMMode, store: CacheStore | None = None) -> None:
        self.mode = mode
        self._store = store
        if store is None and mode != "live":
            _log.debug("llm.cache_disabled", mode=mode, reason="no store configured")

    @property
    def enabled(self) -> bool:
        return self._store is not None

    @property
    def reads(self) -> bool:
        return self.enabled and self.mode in ("cache_first", "replay_only")

    @property
    def may_call_provider(self) -> bool:
        """False only in replay_only with a store — the one mode that must stay offline."""
        return not (self.reads and self.mode == "replay_only")

    async def get(self, spec: ModelSpec, request: ChatRequest) -> ChatResponse | None:
        if not self.reads or self._store is None:
            return None
        payload = await self._store.get(cache_key(spec, request))
        return None if payload is None else _to_response(payload)

    async def put(self, spec: ModelSpec, request: ChatRequest, response: ChatResponse) -> None:
        if self._store is None:
            return
        await self._store.put(cache_key(spec, request), _to_payload(spec, request, response))

    def miss(self, spec: ModelSpec, request: ChatRequest) -> CacheMissError:
        """The error raised when replay_only finds nothing. Names the fix."""
        return CacheMissError(
            f"No recorded response for {spec.name} (key {cache_key(spec, request)[:12]}…). "
            "Re-record with `make record` or set SIMUFISH_LLM_MODE=cache_first.",
            provider=spec.provider,
            model=spec.name,
        )


def _to_payload(spec: ModelSpec, request: ChatRequest, response: ChatResponse) -> dict[str, Any]:
    return {
        "model": response.model,
        "provider": response.provider,
        "text": response.text,
        "finish_reason": response.finish_reason,
        "truncated": response.truncated,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
        "estimated_usage": response.usage.estimated,
        "latency_ms": response.latency_ms,
        # Kept for debugging a surprising replay: what exactly was asked.
        "request": {
            "messages": [[m.role, m.content] for m in request.messages],
            "sampling": asdict(request.sampling.for_spec(spec)),
            "prompt_version": request.prompt_version,
        },
    }


def _to_response(payload: dict[str, Any]) -> ChatResponse:
    return ChatResponse(
        text=str(payload["text"]),
        model=str(payload["model"]),
        provider=str(payload["provider"]),
        usage=Usage(
            input_tokens=int(payload["input_tokens"]),
            output_tokens=int(payload["output_tokens"]),
            estimated=bool(payload.get("estimated_usage", False)),
        ),
        # A replay took no provider time; keep the recorded figure for reference.
        latency_ms=0.0,
        finish_reason=payload.get("finish_reason"),
        truncated=bool(payload.get("truncated", False)),
        metadata={"cache_hit": True, "recorded_latency_ms": payload.get("latency_ms")},
    )
