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
* **Unit vectors are part of the contract.** Every vector leaving an `Embedder`
  has an L2 norm of 1, which is what makes cosine distance and inner product the
  same ranking and lets pgvector use either operator. `bge-small-en-v1.5` already
  normalises, so this is enforcement rather than arithmetic — and the point of
  enforcing it is the day the model is swapped for one that does not.
* **Embedding the same text twice is waste, so it is cached by content.** The key
  is `(sha256 of the exact string embedded, model)`. A hash of the input is a
  fact about the input, so a cache keyed that way can never serve a stale answer:
  different text, different key. The model is in the key because the same
  sentence under a different encoder is a different vector.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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
        vectors = await asyncio.to_thread(_encode, embedding, texts)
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


def text_sha256(text: str) -> str:
    """The cache key for one text: a hash of **exactly** what gets embedded.

    Deliberately not normalised. `dedupe_key` folds whitespace because two
    spellings of the same observation are the same memory; this hash must not,
    because two spellings of the same observation are two different model inputs
    and hashing them together would serve one's vector for the other. A caller
    that wants whitespace-insensitive hits normalises before calling.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _encode(embedding: Any, texts: Sequence[str]) -> list[list[float]]:
    """Run the model and return unit vectors. Called in a worker thread.

    Normalising here rather than in the caller keeps the guarantee attached to
    the only place vectors are produced. The division is done on the numpy array
    fastembed hands back, before `tolist`, so it costs one vectorised pass
    instead of 384 Python multiplications per text.
    """
    vectors: list[list[float]] = []
    for vector in embedding.embed(texts):
        norm = float(vector @ vector) ** 0.5
        # A zero vector has no direction to preserve; it is returned as it came
        # rather than turned into NaNs, and a model that produces one is broken
        # in a way the dimension check below will not catch.
        vectors.append((vector / norm).tolist() if norm > 0.0 else vector.tolist())
    return vectors


class EmbeddingCacheStore(Protocol):
    """Persistence for vectors already computed, keyed by content hash.

    Batched on both sides: a round embeds a hundred observations at once, and a
    hundred single-key round trips to Postgres would cost more than the model
    call they are meant to avoid.
    """

    async def get_many(self, keys: Sequence[str], *, model: str) -> dict[str, list[float]]: ...

    async def put_many(self, vectors: Mapping[str, Sequence[float]], *, model: str) -> None: ...


class InMemoryEmbeddingCache:
    """Default store: tests, and anything running without a database."""

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], list[float]] = {}

    async def get_many(self, keys: Sequence[str], *, model: str) -> dict[str, list[float]]:
        found = {}
        for key in keys:
            vector = self.entries.get((key, model))
            if vector is not None:
                found[key] = vector
        return found

    async def put_many(self, vectors: Mapping[str, Sequence[float]], *, model: str) -> None:
        for key, vector in vectors.items():
            self.entries[(key, model)] = list(vector)


@dataclass(frozen=True)
class EmbeddingCacheStats:
    """Three counters, because a hit rate alone hides where the saving came from.

    `requested` is texts asked for, `hits` is texts the store answered, and
    `embedded` is texts the model actually saw. They do not sum, and the gap is
    the point: `deduped` is the texts that were repeats *within one batch*, saved
    without the store knowing anything.
    """

    requested: int = 0
    hits: int = 0
    embedded: int = 0

    @property
    def deduped(self) -> int:
        return self.requested - self.hits - self.embedded

    @property
    def hit_rate(self) -> float:
        return self.hits / self.requested if self.requested else 0.0


class CachingEmbedder:
    """An `Embedder` that asks the store before it asks the model.

    Two savings, not one. The store removes work repeated across rounds and
    across runs — the same scenario text, the same entity names, the same seeded
    corpus — and in-batch deduplication removes work repeated inside a single
    call, which matters because sixteen agents in one round routinely observe the
    same event and compress it to the same sentence.

    A cache failure is logged and ignored. The vectors are reproducible from the
    model, so a store that is down should slow the system, not stop it — the same
    reasoning that makes `build_embedder` return `None` rather than raise.
    """

    def __init__(self, inner: Embedder, store: EmbeddingCacheStore) -> None:
        self._inner = inner
        self._store = store
        self._requested = 0
        self._hits = 0
        self._embedded = 0

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def dimensions(self) -> int:
        return self._inner.dimensions

    @property
    def stats(self) -> EmbeddingCacheStats:
        return EmbeddingCacheStats(
            requested=self._requested, hits=self._hits, embedded=self._embedded
        )

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        keys = [text_sha256(text) for text in texts]
        # Insertion-ordered and first-wins, so the model sees each distinct text
        # once and the order of `missing` below is stable.
        unique: dict[str, str] = {}
        for key, text in zip(keys, texts, strict=True):
            unique.setdefault(key, text)

        cached = await self._read(list(unique))
        missing = [key for key in unique if key not in cached]
        if missing:
            fresh = await self._inner.embed([unique[key] for key in missing])
            new = dict(zip(missing, fresh, strict=True))
            cached.update(new)
            await self._write(new)

        self._requested += len(texts)
        self._hits += sum(1 for key in keys if key not in missing)
        self._embedded += len(missing)
        return [cached[key] for key in keys]

    async def _read(self, keys: Sequence[str]) -> dict[str, list[float]]:
        try:
            found = await self._store.get_many(keys, model=self._inner.model)
        except Exception as exc:
            _log.warning("embeddings.cache_read_failed", error=f"{type(exc).__name__}: {exc}")
            return {}
        # A stored vector of the wrong width means this model name has been used
        # for two different encoders — a re-embedding that half-finished. Serving
        # it would put a 768-d row into a 384-d column three layers from here, so
        # it is dropped and re-embedded instead.
        wrong = [key for key, vector in found.items() if len(vector) != self._inner.dimensions]
        for key in wrong:
            del found[key]
        if wrong:
            _log.warning(
                "embeddings.cache_wrong_dimensions",
                model=self._inner.model,
                expected=self._inner.dimensions,
                dropped=len(wrong),
            )
        return found

    async def _write(self, vectors: Mapping[str, Sequence[float]]) -> None:
        try:
            await self._store.put_many(vectors, model=self._inner.model)
        except Exception as exc:
            _log.warning("embeddings.cache_write_failed", error=f"{type(exc).__name__}: {exc}")


async def build_embedder(
    settings: Settings, *, cache: EmbeddingCacheStore | None = None
) -> Embedder | None:
    """The configured embedder, or `None` if there is not one to be had.

    Returns `None` for both "switched off" and "could not be loaded", because the
    callers treat them the same way: do the thing that does not need vectors. The
    difference is in the log, where it belongs.

    The warm-up runs on the bare model, before the cache is wrapped around it, so
    that a startup probe does not leave a row for the word "warm" in a table
    meant to hold the corpus.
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
    if cache is None:
        return embedder
    return CachingEmbedder(embedder, cache)
