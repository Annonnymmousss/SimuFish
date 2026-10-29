"""Measure embedding throughput and what the cache and half precision cost.

The roadmap asks for throughput on 1k texts on this CPU, because the write path's
shape depends on it: if embedding a round's observations takes a second, it
belongs inline in the round; if it takes a minute, it belongs in a worker.

Three things are measured rather than assumed:

* **Throughput against batch size.** onnxruntime batches internally, so texts per
  second is a function of how many are handed over at once, and the curve is what
  tells the write path how to group a round's observations.
* **What a cache hit saves.** The interesting number is not the ratio — a dict
  lookup beats a neural network, which needs no benchmark — but whether the round
  trip to Postgres is cheap enough to be worth making at all for small batches.
* **What `halfvec` costs in similarity.** 5.1 chose half precision to halve the
  index, and the cache stores the same way, so every vector the system compares
  has been through a 16-bit round trip. The question is whether that moves a
  cosine similarity enough to reorder results.

    make bench-embeddings        # needs `make up` for the cache and halfvec parts
"""

from __future__ import annotations

import asyncio
import statistics
import time
from collections.abc import Sequence

from app.core.config import Settings, get_settings
from app.infra.db import Database
from app.infra.repositories.embedding_cache import PostgresEmbeddingCache
from app.memory.embeddings import (
    CachingEmbedder,
    FastEmbedEmbedder,
    InMemoryEmbeddingCache,
    text_sha256,
)

BATCHES = (1, 8, 32, 128, 1000)
REPEATS = 3


def corpus(count: int) -> list[str]:
    """Texts shaped like the memories this will actually embed: one compressed
    observation per line, in an agent's voice, with an id kept in it."""
    return [
        f"In round {index % 20}, Beta Payroll cut its seat price to "
        f"{900 + index % 300} INR and I heard about it from event ev_{index}."
        for index in range(count)
    ]


async def throughput(embedder: FastEmbedEmbedder, texts: Sequence[str]) -> float:
    """Median texts per second over `REPEATS` passes."""
    rates = []
    for _ in range(REPEATS):
        started = time.perf_counter()
        await embedder.embed(texts)
        elapsed = time.perf_counter() - started
        rates.append(len(texts) / elapsed)
    return statistics.median(rates)


async def main() -> None:
    settings: Settings = get_settings()
    embedder = FastEmbedEmbedder(settings.embedding_model, settings.embedding_dim)

    started = time.perf_counter()
    await embedder.embed(["warm"])
    load_ms = (time.perf_counter() - started) * 1000
    print(f"model {settings.embedding_model} loaded in {load_ms:.0f}ms\n")

    print(f"{'batch':>7}{'texts/s':>12}{'per text':>11}{'1k would take':>16}")
    print("-" * 46)
    for size in BATCHES:
        rate = await throughput(embedder, corpus(size))
        print(f"{size:>7}{rate:>12.0f}{1000 / rate:>9.2f}ms{1000 / rate:>14.2f}s")

    # --- what the cache saves -------------------------------------------------
    texts = corpus(1000)
    memory_cache = CachingEmbedder(embedder, InMemoryEmbeddingCache())
    started = time.perf_counter()
    await memory_cache.embed(texts)
    cold = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    await memory_cache.embed(texts)
    warm = (time.perf_counter() - started) * 1000
    print(
        f"\n1000 texts, in-memory cache: cold {cold:.0f}ms, warm {warm:.0f}ms "
        f"({cold / warm:.0f}x), hit rate {memory_cache.stats.hit_rate:.2f}"
    )

    db = Database(settings.database_url, pool_size=2, max_overflow=0)
    try:
        await db.ping()
    except Exception as exc:
        print(f"\nno database ({type(exc).__name__}): skipping the Postgres cache and halfvec")
        await db.dispose()
        return

    store = PostgresEmbeddingCache(db)
    postgres_cache = CachingEmbedder(embedder, store)
    started = time.perf_counter()
    await postgres_cache.embed(texts)
    cold = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    await postgres_cache.embed(texts)
    warm = (time.perf_counter() - started) * 1000
    print(
        f"1000 texts, Postgres cache: cold {cold:.0f}ms, warm {warm:.0f}ms "
        f"({cold / warm:.1f}x), hit rate {postgres_cache.stats.hit_rate:.2f}"
    )

    # --- what half precision costs -------------------------------------------
    sample = corpus(200)
    keys = [text_sha256(text) for text in sample]
    exact = await embedder.embed(sample)
    await store.put_many(dict(zip(keys, exact, strict=True)), model="bench")
    stored = await store.get_many(keys, model="bench")
    drift = [
        abs(1.0 - sum(a * b for a, b in zip(vector, stored[key], strict=True)))
        for key, vector in zip(keys, exact, strict=True)
    ]
    print(
        f"\nhalfvec round trip over {len(sample)} vectors: self-similarity drifts by "
        f"median {statistics.median(drift):.2e}, max {max(drift):.2e}"
    )
    print(
        "A reordering needs two neighbours closer together than that, which is a tie "
        "rather than a ranking."
    )
    await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
