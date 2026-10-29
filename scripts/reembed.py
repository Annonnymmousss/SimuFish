"""Re-embed stored memories after an embedding model change.

Written now, before it is needed, because the moment it *is* needed is the moment
a model swap has already left the store holding vectors from two encoders — and
two encoders in one column is not a degraded index, it is a wrong one: a cosine
distance between a `bge-small` vector and an `e5-small` vector is a number with
no meaning, so retrieval returns confident nonsense rather than nothing.

What makes that recoverable is that `memories.embedding_model` records which
encoder produced each row, so the set still to convert is a query rather than a
guess. This script is therefore **resumable by construction**: it selects rows
whose model is not the configured one (or is null, which is a memory written but
never embedded), converts a batch, commits, and repeats. Interrupt it and run it
again and it picks up exactly where it stopped.

**It deliberately crosses every namespace.** `MemoryRepository` makes that
impossible on purpose, which is why this does not use it: an operator converting
a store is the one caller that genuinely needs every agent's rows, and the honest
way to express that is a separate, obviously-named admin tool rather than an
optional argument that weakens the repository for everyone.

A change in *dimensions* is a different and larger job: the column type itself is
`halfvec(384)`, so a 768-d model needs a migration to widen it and a rebuild of
the HNSW index. This script refuses that case rather than failing a thousand rows
at a time, and says what to do instead.

    uv run python -m scripts.reembed --dry-run
    uv run python -m scripts.reembed
"""

from __future__ import annotations

import argparse
import asyncio
import time

from app.core.config import Settings, get_settings
from app.infra.db import Database
from app.infra.models import EMBEDDING_DIMENSIONS, MemoryRow
from app.infra.repositories.embedding_cache import PostgresEmbeddingCache
from app.memory.embeddings import Embedder, build_embedder
from sqlalchemy import func, or_, select

BATCH = 256


async def pending(db: Database, model: str) -> int:
    statement = (
        select(func.count())
        .select_from(MemoryRow)
        .where(or_(MemoryRow.embedding_model.is_(None), MemoryRow.embedding_model != model))
    )
    async with db.session() as session:
        return int((await session.execute(statement)).scalar_one())


async def convert_batch(db: Database, embedder: Embedder, size: int) -> int:
    """One batch, one transaction. Returns how many rows were converted."""
    statement = (
        select(MemoryRow)
        .where(
            or_(
                MemoryRow.embedding_model.is_(None),
                MemoryRow.embedding_model != embedder.model,
            )
        )
        # Ordered so progress is legible and a crash leaves a contiguous front,
        # not a scatter of converted rows across the table.
        .order_by(MemoryRow.ingested_at, MemoryRow.id)
        .limit(size)
    )
    async with db.session() as session:
        rows = (await session.execute(statement)).scalars().all()
        if not rows:
            return 0
        vectors = await embedder.embed([row.text for row in rows])
        for row, vector in zip(rows, vectors, strict=True):
            row.embedding = list(vector)
            row.embedding_model = embedder.model
        await session.commit()
        return len(rows)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="count the work, change nothing")
    parser.add_argument("--batch", type=int, default=BATCH)
    arguments = parser.parse_args()

    settings: Settings = get_settings()
    if settings.embedding_dim != EMBEDDING_DIMENSIONS:
        raise SystemExit(
            f"configured for {settings.embedding_dim} dimensions but the column is "
            f"halfvec({EMBEDDING_DIMENSIONS}). A width change needs a migration that alters "
            "the column type and rebuilds the HNSW index; re-embedding into the old width "
            "would fail row by row. Write that migration first."
        )

    db = Database(settings.database_url, pool_size=2, max_overflow=0)
    embedder = await build_embedder(settings, cache=PostgresEmbeddingCache(db))
    if embedder is None:
        raise SystemExit("no embedder available; nothing can be re-embedded")

    total = await pending(db, embedder.model)
    print(f"{total} rows are not embedded by {embedder.model}")
    if arguments.dry_run or total == 0:
        await db.dispose()
        return

    done = 0
    started = time.perf_counter()
    while True:
        converted = await convert_batch(db, embedder, arguments.batch)
        if converted == 0:
            break
        done += converted
        rate = done / (time.perf_counter() - started)
        print(f"  {done}/{total} at {rate:.0f} rows/s", flush=True)

    print(f"converted {done} rows in {time.perf_counter() - started:.1f}s")
    await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
