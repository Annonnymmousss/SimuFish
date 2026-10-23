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
from app.memory.embeddings import Embedder, FastEmbedEmbedder, build_embedder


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
    def tolist(self) -> list[float]:
        return list(self)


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
