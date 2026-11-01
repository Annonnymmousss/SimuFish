"""Memory indexes: GIN on the full-text column, and deliberately no HNSW.

5.3 measured the two candidate indexes rather than assuming them, and they came
out opposite ways. The numbers are in `docs/notes/05-memory-storage-and-write-path.md`
and `make bench-index` reproduces them; the short version:

**GIN on `search` is created.** On a selective term it takes keyword search from
1.3 ms to 0.3 ms for one agent and from 6.4 ms to 0.3 ms across a whole run, for
3.9 MB at 50k rows and a 0.1 s build. It is also *well behaved*: the planner has
statistics for a `tsquery`, so it uses the index when the term is rare and
ignores it when the term is in every row — measured both ways.

**HNSW on `embedding` is NOT created, and that is the finding, not an omission.**
Every retrieval in this system is scoped to one agent in one run, which at 50k
rows is about 2,200 open memories. Postgres orders those *exactly* in 1.1 ms
(p95 1.2 ms), against an exit criterion of 150 ms. An HNSW index cannot filter as
it walks its graph, so under that filter it returned **recall 0.068** at
`ef_search=20` — it drops nineteen of twenty correct memories — and even at
`ef_search=640` reached only 0.73 while being *slower* than the exact scan. The
unfiltered case is the one an approximate index is built for, and even there the
trade was poor: recall 0.90 at `ef_search=1000`, 3.4 ms against 6.1 ms exact.
A 1.8x speed-up is not worth losing a tenth of the answers, 56 MB of index, and
a rebuild obligation.

The index is therefore not created, and `MemoryRepository.nearest()` carries an
optimisation fence so that creating one later for some other query cannot
silently degrade per-agent retrieval. When it becomes worth revisiting — a single
agent holding six figures of open memories, which this project will not reach —
the DDL is one statement:

    SET maintenance_work_mem = '512MB';   -- a parallel build also needs /dev/shm
    CREATE INDEX ix_memories_embedding_hnsw ON memories
    USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 100);

built *after* the bulk load, never before.

Revision ID: 0012
Revises: 0011
"""

from __future__ import annotations

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Created here rather than in 0011 because an index belongs after the rows it
    # indexes: building it on an empty table and letting 50k inserts maintain it
    # is slower than building it once at the end. For GIN the difference is
    # small; the habit is what matters, and 5.5's loader follows it.
    op.create_index(
        "ix_memories_search",
        "memories",
        ["search"],
        unique=False,
        postgresql_using="gin",
    )


def downgrade() -> None:
    op.drop_index("ix_memories_search", table_name="memories")
