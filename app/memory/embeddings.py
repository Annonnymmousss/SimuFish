"""Text to vectors, behind one contract.

Lives in the memory layer because that is the part that will depend on it most —
Phase 5 embeds every memory on write and Phase 6 embeds every query — but entity
resolution needs it first, which is why it arrives here in Phase 4.

Three decisions worth stating:

* **Local, not an API.** `BAAI/bge-small-en-v1.5` through `fastembed` runs on
  onnxruntime: no torch, a ~70 MB model, no network per call, no rate limit, and
  no quota. Embedding a few dozen entity names should not consume any part of a
  20-requests-per-day budget, and Phase 5 will embed thousands of memories.
* **Loaded lazily and failing soft.** The model is fetched on first use and cached
  on disk. If it cannot be loaded — no network on a fresh machine, or a sandbox
  with no cache — callers get `None` rather than an exception, and the features
  built on it degrade instead of the application refusing to boot. Resolution
  falls back to normalisation; `/readyz` says `degraded` and names the reason.
* **Async in name, threaded in fact.** onnxruntime is synchronous and CPU-bound,
  so `embed` hands it to a worker thread. Pretending otherwise would block the
  event loop in the middle of a graph that has sixteen branches in flight.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable

from app.core.config import Settings
from app.core.logging import get_logger

_log = get_logger("app.memory.embeddings")


@runtime_checkable
class Embedder(Protocol):
    """What the rest of the system needs of an embedding model."""

    @property
    def model(self) -> str: ...

    @property
    def dimensions(self) -> int: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, in the order given."""
        ...


class FastEmbedEmbedder:
    """`fastembed` behind the contract, loaded on first use."""

    def __init__(self, model: str, dimensions: int) -> None:
        self._model = model
        self._dimensions = dimensions
        self._embedding: Any | None = None
        # One load at a time: sixteen branches calling `embed` on a cold model
        # would otherwise each start their own download.
        self._lock = asyncio.Lock()

    @property
    def model(self) -> str:
        return self._model

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @property
    def loaded(self) -> bool:
        return self._embedding is not None

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        embedding = await self._load()
        vectors = await asyncio.to_thread(lambda: [v.tolist() for v in embedding.embed(texts)])
        if vectors and len(vectors[0]) != self._dimensions:
            # Caught here rather than by pgvector rejecting a write in Phase 5,
            # where the error would be a column type mismatch three layers away.
            raise ValueError(
                f"{self._model} returned {len(vectors[0])} dimensions, "
                f"configured for {self._dimensions}"
            )
        return vectors

    async def _load(self) -> Any:
        async with self._lock:
            if self._embedding is None:
                from fastembed import TextEmbedding

                self._embedding = await asyncio.to_thread(TextEmbedding, self._model)
                _log.info("embeddings.loaded", model=self._model, dimensions=self._dimensions)
            return self._embedding


async def build_embedder(settings: Settings) -> Embedder | None:
    """The configured embedder, or `None` if there is not one to be had.

    Returns `None` for both "switched off" and "could not be loaded", because the
    callers treat them the same way: do the thing that does not need vectors. The
    difference is in the log, where it belongs.
    """
    if not settings.embeddings_enabled:
        _log.info("embeddings.disabled")
        return None
    embedder = FastEmbedEmbedder(settings.embedding_model, settings.embedding_dim)
    try:
        # Loaded eagerly at startup rather than on the first build: a 70 MB
        # download in the middle of a graph would look like a hung node.
        await embedder.embed(["warm"])
    except Exception as exc:
        _log.warning(
            "embeddings.unavailable",
            model=settings.embedding_model,
            error=f"{type(exc).__name__}: {exc}",
        )
        return None
    return embedder
