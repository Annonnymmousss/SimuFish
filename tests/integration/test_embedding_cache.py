"""The embedding cache against real Postgres, where half precision is real.

The unit tests prove the wrapper's arithmetic with a dict behind it. What only a
database can answer is what the storage choice does to the vectors: the cache
column is `halfvec(384)`, so every vector that comes back out of it has been
through a 16-bit round trip and is **not** the one that went in. These tests
establish what that costs and, more importantly, that it costs nothing extra —
the memory rows are half precision too, so a cache hit stores exactly what a
fresh embedding would have stored.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import pytest
from app.core.config import Settings
from app.infra.db import Database
from app.infra.repositories.embedding_cache import PostgresEmbeddingCache
from app.memory.embeddings import CachingEmbedder, text_sha256

MODEL = "test-model"


def unit_vector(seed: int, dimensions: int = 384) -> list[float]:
    """A deterministic, normalised vector — the shape a real embedder returns."""
    values = [math.sin(seed * 0.37 + index * 0.11) for index in range(dimensions)]
    norm = math.sqrt(sum(value * value for value in values))
    return [value / norm for value in values]


class ScriptedEmbedder:
    """Returns a fixed vector per text and records what it was asked for."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    @property
    def model(self) -> str:
        return MODEL

    @property
    def dimensions(self) -> int:
        return 384

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.seen.extend(texts)
        return [unit_vector(len(text)) for text in texts]


@pytest.fixture
async def db(database: Settings) -> Database:
    return Database(database.database_url, pool_size=2, max_overflow=0)


async def test_a_vector_survives_the_round_trip_well_enough_to_rank(db: Database) -> None:
    """Not bit-identical, and it does not need to be. `halfvec` keeps about three
    decimal digits, so what matters is whether the similarity between a query and
    its own stored vector is still 1 to within far less than the gap between two
    genuinely different neighbours."""
    store = PostgresEmbeddingCache(db)
    original = unit_vector(7)
    key = text_sha256("beta cut prices")
    await store.put_many({key: original}, model=MODEL)

    [stored] = (await store.get_many([key], model=MODEL)).values()

    assert len(stored) == 384
    self_similarity = sum(a * b for a, b in zip(original, stored, strict=True))
    assert self_similarity == pytest.approx(1.0, abs=1e-3)
    assert stored != original, "half precision is lossy, and pretending otherwise would be a lie"


async def test_the_cache_does_not_change_what_gets_stored(db: Database) -> None:
    """The property that makes the loss acceptable rather than merely small.

    A memory's own `embedding` column is `halfvec` as well, so the vector that
    reaches it has been truncated either way: the cache returns `half(v)`, and a
    fresh embed returns `v` which the column then truncates to `half(v)`. Storing
    a cached vector therefore lands on exactly the same bytes — the round trip is
    idempotent, so a cache hit is indistinguishable from a cache miss in the row
    it produces.
    """
    store = PostgresEmbeddingCache(db)
    original = unit_vector(11)
    key = text_sha256("once")
    await store.put_many({key: original}, model=MODEL)
    once = (await store.get_many([key], model=MODEL))[key]

    # Store what came back, as the write path would.
    await store.put_many({text_sha256("twice"): once}, model=MODEL)
    twice = (await store.get_many([text_sha256("twice")], model=MODEL))[text_sha256("twice")]

    assert once == twice, "half -> float -> half is a fixed point"


async def test_a_second_run_of_the_same_scenario_embeds_nothing(db: Database) -> None:
    """Why the cache is in Postgres rather than in the process: the saving that
    matters spans runs, and an A/B comparison re-embeds the same corpus."""
    store = PostgresEmbeddingCache(db)
    texts = ["alpha", "beta", "gamma"]

    first = ScriptedEmbedder()
    await CachingEmbedder(first, store).embed(texts)

    second = ScriptedEmbedder()
    embedder = CachingEmbedder(second, store)
    await embedder.embed(texts)

    assert first.seen == texts
    assert second.seen == [], "a different process, the same vectors"
    assert embedder.stats.hit_rate == 1.0


async def test_two_workers_embedding_the_same_text_do_not_collide(db: Database) -> None:
    """`ON CONFLICT DO NOTHING`, because the loser of the race has nothing to add:
    the same text under the same model is the same vector."""
    store = PostgresEmbeddingCache(db)
    key = text_sha256("contested")

    await store.put_many({key: unit_vector(3)}, model=MODEL)
    await store.put_many({key: unit_vector(3)}, model=MODEL)

    assert len(await store.get_many([key], model=MODEL)) == 1


async def test_an_unknown_key_is_a_miss_rather_than_an_error(db: Database) -> None:
    store = PostgresEmbeddingCache(db)

    assert await store.get_many([text_sha256("never seen")], model=MODEL) == {}
    assert await store.get_many([], model=MODEL) == {}


async def test_one_model_cannot_read_anothers_rows(db: Database) -> None:
    store = PostgresEmbeddingCache(db)
    key = text_sha256("shared text")
    await store.put_many({key: unit_vector(5)}, model="model-a")

    assert await store.get_many([key], model="model-b") == {}
    assert await store.get_many([key], model="model-a") != {}


async def test_a_wrong_width_vector_is_refused_by_the_column(db: Database) -> None:
    """The last line of defence under the wrapper's own dimension check: a model
    swap that forgot the migration fails here rather than storing a vector no
    index can compare."""
    store = PostgresEmbeddingCache(db)

    with pytest.raises(Exception, match="expected 384 dimensions"):
        await store.put_many({text_sha256("wide"): [0.1] * 768}, model=MODEL)
