"""The embedder contract, and what happens when there is not one.

The real model is exercised by a live check rather than here: a test that
downloads 70 MB is not a unit test, and CI has no business fetching one. What is
tested is the part that has caused outages in every project that has ever loaded
a model at startup — the behaviour when it cannot be loaded.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from app.core.config import Settings
from app.memory.embeddings import (
    CachingEmbedder,
    Embedder,
    EmbeddingCacheStore,
    FastEmbedEmbedder,
    InMemoryEmbeddingCache,
    build_embedder,
    text_sha256,
)


class FakeTextEmbedding:
    """Stands in for `fastembed.TextEmbedding`, including its numpy-ish vectors."""

    def __init__(self, model: str, dimensions: int = 384, fail: bool = False) -> None:
        if fail:
            raise RuntimeError("could not fetch the model")
        self.model = model
        self.dimensions = dimensions
        self.batches: list[list[str]] = []

    def embed(self, texts: Sequence[str]) -> list[Any]:
        self.batches.append(list(texts))
        return [_Vector([0.1] * self.dimensions) for _ in texts]


class _Vector(list[float]):
    """Enough of a numpy array for `_encode`: a dot product and a scalar divide.

    The double has to model normalisation, because normalisation is where the
    "every vector is a unit vector" guarantee is made — a stand-in that skipped
    it would let that guarantee break untested.
    """

    def tolist(self) -> list[float]:
        return list(self)

    def __matmul__(self, other: Sequence[float]) -> float:
        return sum(a * b for a, b in zip(self, other, strict=True))

    def __truediv__(self, scalar: float) -> _Vector:
        return _Vector(value / scalar for value in self)


async def test_the_protocol_is_satisfied_by_the_implementation() -> None:
    """Runtime-checkable, so a dependency can honestly answer "is there one"."""
    assert isinstance(FastEmbedEmbedder("m", 384), Embedder)


async def test_vectors_come_back_one_per_text_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    embedder = FastEmbedEmbedder("test-model", 384)
    monkeypatch.setattr(
        "fastembed.TextEmbedding", lambda model: FakeTextEmbedding(model), raising=False
    )

    vectors = await embedder.embed(["one", "two", "three"])

    assert len(vectors) == 3
    assert all(len(vector) == 384 for vector in vectors)
    assert embedder.loaded


async def test_an_empty_request_does_not_load_the_model() -> None:
    """Resolution calls this with nothing to do on a single-entity world."""
    embedder = FastEmbedEmbedder("test-model", 384)

    assert await embedder.embed([]) == []
    assert not embedder.loaded, "no 70 MB download to answer a question with no texts"


async def test_the_model_is_loaded_once_however_many_branches_ask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sixteen chunk branches calling a cold embedder must not start sixteen
    downloads."""
    import asyncio

    loads = 0

    def build(model: str) -> FakeTextEmbedding:
        nonlocal loads
        loads += 1
        return FakeTextEmbedding(model)

    embedder = FastEmbedEmbedder("test-model", 384)
    monkeypatch.setattr("fastembed.TextEmbedding", build, raising=False)

    await asyncio.gather(*(embedder.embed(["text"]) for _ in range(8)))

    assert loads == 1


async def test_a_dimension_mismatch_is_caught_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rather than by pgvector rejecting a write in Phase 5, where the error is a
    column type mismatch three layers from the cause."""
    embedder = FastEmbedEmbedder("test-model", 384)
    monkeypatch.setattr(
        "fastembed.TextEmbedding",
        lambda model: FakeTextEmbedding(model, dimensions=512),
        raising=False,
    )

    with pytest.raises(ValueError, match="512 dimensions"):
        await embedder.embed(["text"])


async def test_switching_embeddings_off_yields_no_embedder() -> None:
    assert await build_embedder(Settings(embeddings_enabled=False)) is None


async def test_a_model_that_will_not_load_degrades_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The behaviour that lets `embeddings_enabled` default to on: a machine with
    no network boots, `/readyz` says degraded, and resolution folds by name only."""
    monkeypatch.setattr(
        "fastembed.TextEmbedding",
        lambda model: FakeTextEmbedding(model, fail=True),
        raising=False,
    )

    assert await build_embedder(Settings(embeddings_enabled=True)) is None


# --------------------------------------------------------------- unit vectors


async def test_every_vector_leaves_normalised(monkeypatch: pytest.MonkeyPatch) -> None:
    """What makes cosine distance and inner product the same ranking, so pgvector
    can use either operator and a dot product is a similarity."""
    embedder = FastEmbedEmbedder("test-model", 384)
    monkeypatch.setattr(
        "fastembed.TextEmbedding", lambda model: FakeTextEmbedding(model), raising=False
    )

    [vector] = await embedder.embed(["text"])

    assert sum(value * value for value in vector) == pytest.approx(1.0)


async def test_a_zero_vector_is_passed_through_rather_than_divided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It has no direction to preserve, and turning it into 384 NaNs would poison
    an index instead of reporting a broken model."""

    class Zeros(FakeTextEmbedding):
        def embed(self, texts: Sequence[str]) -> list[Any]:
            return [_Vector([0.0] * 384) for _ in texts]

    embedder = FastEmbedEmbedder("test-model", 384)
    monkeypatch.setattr("fastembed.TextEmbedding", lambda model: Zeros(model), raising=False)

    [vector] = await embedder.embed(["text"])

    assert vector == [0.0] * 384


# ------------------------------------------------------------------- the key


def test_the_key_is_a_hash_of_exactly_what_gets_embedded() -> None:
    """Deliberately *not* normalised, unlike `dedupe_key`: two spellings are two
    model inputs, and hashing them together would serve one's vector for the
    other."""
    assert text_sha256("Beta cut prices") != text_sha256("beta  cut prices")
    assert text_sha256("Beta cut prices") == text_sha256("Beta cut prices")
    assert len(text_sha256("x")) == 64


# ---------------------------------------------------------- the caching wrapper


class CountingEmbedder:
    """An embedder that records every text it was asked to encode."""

    def __init__(self, dimensions: int = 4, model: str = "test-model") -> None:
        self._dimensions = dimensions
        self._model = model
        self.seen: list[list[str]] = []

    @property
    def model(self) -> str:
        return self._model

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.seen.append(list(texts))
        return [[float(len(text))] * self._dimensions for text in texts]

    @property
    def calls(self) -> int:
        return sum(len(batch) for batch in self.seen)


async def test_a_second_round_embedding_the_same_text_calls_no_model() -> None:
    inner = CountingEmbedder()
    embedder = CachingEmbedder(inner, InMemoryEmbeddingCache())

    first = await embedder.embed(["alpha", "beta"])
    second = await embedder.embed(["alpha", "beta"])

    assert first == second, "a hit returns what the model returned"
    assert inner.calls == 2, "only the first pass reached the model"
    assert embedder.stats.hit_rate == 0.5, "two of four requests were served"


async def test_the_same_text_twice_in_one_batch_is_embedded_once() -> None:
    """Sixteen agents observing one event compress it to the same sentence, so
    this is the common case in a round, not an edge case."""
    inner = CountingEmbedder()
    embedder = CachingEmbedder(inner, InMemoryEmbeddingCache())

    vectors = await embedder.embed(["same", "other", "same"])

    assert inner.seen == [["same", "other"]], "the model saw each distinct text once"
    assert vectors[0] == vectors[2], "and both positions got the answer"
    assert embedder.stats.deduped == 1, "counted as a saving the store knew nothing about"
    assert embedder.stats.hits == 0, "but not as a hit: nothing was stored yet"


async def test_vectors_come_back_in_the_order_asked_for_not_the_order_computed() -> None:
    """Half the texts cached and half not, which is where an index-juggling bug
    would show up as silently mismatched vectors."""
    inner = CountingEmbedder()
    store = InMemoryEmbeddingCache()
    embedder = CachingEmbedder(inner, store)
    await embedder.embed(["bb", "dddd"])

    vectors = await embedder.embed(["a", "bb", "ccc", "dddd"])

    assert [vector[0] for vector in vectors] == [1.0, 2.0, 3.0, 4.0]


async def test_one_model_cannot_serve_anothers_vectors() -> None:
    """The model is in the key because the same sentence under a different
    encoder is a different vector."""
    store = InMemoryEmbeddingCache()
    first = CachingEmbedder(CountingEmbedder(model="model-a"), store)
    await first.embed(["text"])

    inner = CountingEmbedder(model="model-b")
    await CachingEmbedder(inner, store).embed(["text"])

    assert inner.calls == 1, "model-b asked its own model rather than reading model-a's row"


async def test_a_stored_vector_of_the_wrong_width_is_dropped_and_recomputed() -> None:
    """The half-finished re-embedding: one model name, two encoders. Serving the
    stale row would push a 768-d vector at a 384-d column three layers away."""
    store = InMemoryEmbeddingCache()
    await store.put_many({text_sha256("text"): [0.5] * 8}, model="test-model")
    inner = CountingEmbedder(dimensions=4)

    [vector] = await CachingEmbedder(inner, store).embed(["text"])

    assert len(vector) == 4
    assert inner.calls == 1


class BrokenStore:
    """A cache that is down, in both directions."""

    def __init__(self) -> None:
        self.reads = 0

    async def get_many(self, keys: Sequence[str], *, model: str) -> dict[str, list[float]]:
        self.reads += 1
        raise RuntimeError("connection refused")

    async def put_many(self, vectors: Any, *, model: str) -> None:
        raise RuntimeError("connection refused")


async def test_a_cache_that_is_down_slows_the_system_rather_than_stopping_it() -> None:
    """Cached vectors are reproducible from the model, so there is nothing here
    worth failing a round over — the same reasoning that makes a model which will
    not load return `None` instead of raising."""
    store = BrokenStore()
    inner = CountingEmbedder()

    vectors = await CachingEmbedder(inner, store).embed(["text"])

    assert len(vectors) == 1
    assert store.reads == 1, "it did try"
    assert inner.calls == 1


async def test_an_empty_request_touches_neither_store_nor_model() -> None:
    store = BrokenStore()
    inner = CountingEmbedder()

    assert await CachingEmbedder(inner, store).embed([]) == []
    assert store.reads == 0
    assert inner.calls == 0


async def test_the_caching_wrapper_is_itself_an_embedder() -> None:
    """So everything built on `Embedder` can be handed one without knowing."""
    embedder = CachingEmbedder(CountingEmbedder(), InMemoryEmbeddingCache())

    assert isinstance(embedder, Embedder)
    assert embedder.model == "test-model"
    assert embedder.dimensions == 4


def test_the_in_memory_store_satisfies_the_contract() -> None:
    """Checked by assignment rather than `isinstance`: the store protocol is not
    runtime-checkable because nothing asks at runtime, and making it so to satisfy
    a test would be the test dictating the design. mypy proves this line."""
    store: EmbeddingCacheStore = InMemoryEmbeddingCache()

    assert store is not None


# ------------------------------------------------------------------- startup


async def test_the_startup_probe_does_not_leave_a_row_for_the_word_warm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The warm-up runs on the bare model, before the cache is wrapped around it:
    a table meant to hold the corpus should not be seeded by a health check."""
    monkeypatch.setattr(
        "fastembed.TextEmbedding", lambda model: FakeTextEmbedding(model), raising=False
    )
    store = InMemoryEmbeddingCache()

    embedder = await build_embedder(Settings(embeddings_enabled=True), cache=store)

    assert isinstance(embedder, CachingEmbedder)
    assert store.entries == {}


async def test_without_a_cache_the_bare_embedder_is_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A caller with no database — a script, a test — still gets vectors."""
    monkeypatch.setattr(
        "fastembed.TextEmbedding", lambda model: FakeTextEmbedding(model), raising=False
    )

    assert isinstance(await build_embedder(Settings(embeddings_enabled=True)), FastEmbedEmbedder)
