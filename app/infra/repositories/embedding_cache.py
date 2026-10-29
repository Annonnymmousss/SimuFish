"""Persistent embedding cache (see `app.memory.embeddings.EmbeddingCacheStore`).

Implements the protocol structurally, so the memory layer never imports this.

**This store owns its own transaction, unlike every other repository here.** The
rule elsewhere is that the service owns the transaction boundary, because a
round's memories and the links between them must land together or not at all. A
cached vector is not like that: it is derived data, reproducible from the model,
and nothing is inconsistent if it survives a round that was rolled back. Tying it
to the caller's transaction would mean a failed round throws away CPU that was
already spent — so it commits on its own, and a failure to do so is logged by the
caller and otherwise ignored.

Writes are `ON CONFLICT DO NOTHING`: two workers embedding the same text produce
the same vector, so the loser of the race has nothing to add.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.infra.db import Database
from app.infra.models import EmbeddingCacheRow


class PostgresEmbeddingCache:
    """`(text_sha256, model)` → vector, in one round trip per batch."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def get_many(self, keys: Sequence[str], *, model: str) -> dict[str, list[float]]:
        if not keys:
            return {}
        statement = select(EmbeddingCacheRow.text_sha256, EmbeddingCacheRow.embedding).where(
            EmbeddingCacheRow.model == model,
            EmbeddingCacheRow.text_sha256.in_(list(keys)),
        )
        async with self._db.session() as session:
            rows = (await session.execute(statement)).all()
        return {key: list(vector) for key, vector in rows}

    async def put_many(self, vectors: Mapping[str, Sequence[float]], *, model: str) -> None:
        if not vectors:
            return
        values = [
            {"text_sha256": key, "model": model, "embedding": list(vector)}
            for key, vector in vectors.items()
        ]
        statement = insert(EmbeddingCacheRow).values(values).on_conflict_do_nothing()
        async with self._db.session() as session:
            await session.execute(statement)
            await session.commit()
