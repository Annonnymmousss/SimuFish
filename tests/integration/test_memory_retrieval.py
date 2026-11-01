"""Nearest-neighbour retrieval: exact, and provably exact under an index.

5.3 measured that an approximate index is the wrong tool for this access
pattern. Every query is scoped to one agent, which at 50k rows is a couple of
thousand vectors, and Postgres orders those exactly in about a millisecond —
while HNSW, which walks a graph it cannot filter by agent, returned **0.068** of
the correct answers at `ef_search=20`.

The failure mode that motivates these tests is not slowness. It is that an index
added later, for a different query, would silently make this one wrong: an agent
reasoning from a twentieth of its memories looks thoughtful, not broken. So the
query is written with an optimisation fence, and the tests below check the
property that fence exists for — once with no vector index, and once with an
HNSW index sitting right there.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import numpy as np
import pytest
from app.core.config import Settings
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from sqlalchemy import text

DIMENSIONS = 384
#: Above the size at which Postgres starts preferring an HNSW index to an exact
#: scan for this query, measured on this schema: it chose exact at 1,000 rows and
#: HNSW at 2,000. The corpus has to sit above that line or `test_the_fence_is_
#: load_bearing` cannot prove the fence matters — and the first version of these
#: tests used 300 rows, passed, and proved nothing.
CORPUS = 2_500


def vectors(count: int, *, seed: int) -> list[list[float]]:
    """Clustered unit vectors, like the generator the benchmark uses.

    Deliberately not random-uniform: in 384 dimensions uniform vectors are all
    about equally far apart, so every ranking is a tie and a test over them
    cannot tell a correct ordering from an arbitrary one.
    """
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(8, DIMENSIONS))
    centres /= np.linalg.norm(centres, axis=1, keepdims=True)
    picked = centres[rng.integers(0, 8, size=count)]
    noisy = picked + rng.normal(scale=0.3, size=(count, DIMENSIONS))
    noisy /= np.linalg.norm(noisy, axis=1, keepdims=True)
    return [[float(value) for value in row] for row in noisy]


def cosine_distance(left: Sequence[float], right: Sequence[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    return 1.0 - dot


def as_stored(values: Sequence[Sequence[float]] | Sequence[float]) -> np.ndarray:
    """What `halfvec` keeps of a vector: 16-bit, back in 32-bit arithmetic.

    The column stores half precision and pgvector casts the query literal to it
    as well, so this is the arithmetic the database actually ranks on. Ranking
    against full-precision vectors instead asks the database to agree with a
    calculation it never performed.
    """
    return np.asarray(values, dtype=np.float16).astype(np.float32)


@pytest.fixture
async def db(database: Settings) -> Database:
    return Database(database.database_url, pool_size=2, max_overflow=0)


async def seed(db: Database, scope: MemoryScope, embeddings: list[list[float]]) -> None:
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        memories = [
            Memory(
                id=uuid.uuid4(),
                run_id=scope.run_id,
                agent_id=scope.agent_id,
                kind="observation",
                text=f"observation number {index}",
                importance=5,
                round=index % 20,
                valid_from=index % 20,
                dedupe_key=dedupe_key(scope.agent_id, (f"ev_{index}",), f"observation {index}"),
            )
            for index in range(len(embeddings))
        ]
        written = await repository.add(memories)
        await repository.set_embeddings(
            {memory.id: vector for memory, vector in zip(written, embeddings, strict=True)},
            model="test-model",
        )
        await session.commit()


async def test_retrieval_is_exact_for_the_vectors_the_database_holds(db: Database) -> None:
    """Exact means exact: the same ids, in the same order, as a brute-force
    ranking — computed at the precision the column stores, which is the only
    ranking the database was ever asked to produce."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    embeddings = vectors(CORPUS, seed=3)
    await seed(db, scope, embeddings)
    query = vectors(1, seed=99)[0]

    async with db.session() as session:
        found = await MemoryRepository(session, scope).nearest(query, limit=10)

    distances = 1.0 - as_stored(embeddings) @ as_stored(query)
    expected = np.argsort(distances, kind="stable")[:10]
    assert [memory.text for memory, _ in found] == [
        f"observation number {index}" for index in expected
    ]
    assert [distance for _, distance in found] == pytest.approx(
        [float(distances[index]) for index in expected], abs=1e-5
    ), "and the distances it reports are the ones it ranked on"


async def test_half_precision_only_reorders_what_is_already_a_tie(db: Database) -> None:
    """What 5.1's storage choice costs at ranking time, as a test rather than a claim.

    Half precision carries about 6e-5 of error in a cosine distance over 384
    dimensions. So the stored-precision ranking can disagree with a
    full-precision one — but only where the two candidates are closer together
    than that, which is a tie being broken, not a ranking being corrupted. The
    assertion is therefore not "the orders match" (they do not, and should not
    be expected to) but "every disagreement is inside the error bar".
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    embeddings = vectors(CORPUS, seed=3)
    await seed(db, scope, embeddings)
    query = vectors(1, seed=99)[0]

    async with db.session() as session:
        found = await MemoryRepository(session, scope).nearest(query, limit=10)

    true_distances = [cosine_distance(query, embedding) for embedding in embeddings]
    returned = [int(memory.text.rsplit(" ", 1)[1]) for memory, _ in found]
    ideal = sorted(range(CORPUS), key=lambda index: true_distances[index])[:10]

    # The worst thing retrieval returned, against the worst thing it should have.
    worst_returned = max(true_distances[index] for index in returned)
    worst_ideal = true_distances[ideal[-1]]
    tolerance = 1e-4
    assert worst_returned - worst_ideal < tolerance, (
        "a memory was returned that is meaningfully worse than the tenth best, "
        "which is a retrieval error rather than a rounding one"
    )
    # Disagreement with the full-precision order is expected and fine; what is
    # checked above is that nothing meaningfully worse got in.


async def test_retrieval_stays_exact_with_an_hnsw_index_present(db: Database) -> None:
    """The regression this subphase exists to prevent.

    An HNSW index created for some other query — a whole-run search, where it
    genuinely wins — must not quietly degrade per-agent retrieval. Without the
    fence the planner answers the ordering from the index, which does not know
    about the agent filter and returns mostly other agents' rows.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    embeddings = vectors(CORPUS, seed=5)
    await seed(db, scope, embeddings)
    query = vectors(1, seed=11)[0]

    async with db.session() as session:
        before = await MemoryRepository(session, scope).nearest(query, limit=10)

    async with db.session() as session:
        await session.execute(
            text(
                "CREATE INDEX ix_test_hnsw ON memories USING hnsw "
                "(embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 100)"
            )
        )
        await session.commit()
    try:
        async with db.session() as session:
            await session.execute(text("SET hnsw.ef_search = 20"))
            repository = MemoryRepository(session, scope)
            after = await repository.nearest(query, limit=10)
            plan = "\n".join(
                row[0]
                for row in (
                    await session.execute(
                        text(f"EXPLAIN {repository._NEAREST.text}"),
                        {
                            "run_id": scope.run_id,
                            "agent_id": scope.agent_id,
                            "vector": "[" + ",".join(repr(v) for v in query) + "]",
                            "limit": 10,
                        },
                    )
                ).all()
            )
    finally:
        async with db.session() as session:
            await session.execute(text("DROP INDEX ix_test_hnsw"))
            await session.commit()

    assert [m.text for m, _ in after] == [m.text for m, _ in before], "same answers, index or not"
    assert "hnsw" not in plan.lower(), f"the fence failed and the planner used the index:\n{plan}"


async def test_a_closed_memory_is_not_retrieved_but_still_exists(db: Database) -> None:
    """Retrieval asks only for what is still true, which is the reason the
    partial index over open rows exists."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    embeddings = vectors(20, seed=7)
    await seed(db, scope, embeddings)
    query = embeddings[0]

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        nearest = await repository.nearest(query, limit=1)
        [(closest, _)] = nearest
        await repository.close(closest.id, at_round=19, superseded_by=None)
        await session.commit()

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        after = await repository.nearest(query, limit=1)
        assert after[0][0].id != closest.id, "superseded memories are not retrieved"
        assert await repository.get(closest.id) is not None, "but the row is still there"


async def test_another_agents_memories_are_not_candidates(db: Database) -> None:
    """The leakage property, asked of the one query most likely to break it:
    nearest-neighbour search does not know about namespaces unless the SQL says
    so, and here it is the fenced subquery that says so."""
    run_id = uuid.uuid4()
    mine = MemoryScope(run_id=run_id, agent_id="buyer_1")
    theirs = MemoryScope(run_id=run_id, agent_id="seller_1")
    embeddings = vectors(40, seed=13)
    await seed(db, mine, embeddings[:20])
    await seed(db, theirs, embeddings[20:])

    async with db.session() as session:
        found = await MemoryRepository(session, mine).nearest(embeddings[25], limit=20)

    assert len(found) == 20
    async with db.session() as session:
        repository = MemoryRepository(session, mine)
        for memory, _ in found:
            assert await repository.get(memory.id) is not None


async def test_a_memory_without_a_vector_is_skipped_rather_than_ranked(db: Database) -> None:
    """A memory written this round but not yet embedded is not infinitely far
    away — it is not comparable, and a null would sort into the results."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        await repository.add(
            [
                Memory(
                    id=uuid.uuid4(),
                    run_id=scope.run_id,
                    agent_id=scope.agent_id,
                    kind="observation",
                    text="not embedded yet",
                    importance=5,
                    round=1,
                    valid_from=1,
                    dedupe_key="unembedded",
                )
            ]
        )
        await session.commit()

    async with db.session() as session:
        assert await MemoryRepository(session, scope).nearest(vectors(1, seed=1)[0]) == []


async def test_a_wrong_width_query_vector_is_refused_by_name(db: Database) -> None:
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        with pytest.raises(ValueError, match="expected 384 dimensions"):
            await repository.nearest([0.1] * 128)
        assert await repository.nearest([]) == []


#: The same query with the fence removed. Used only to prove the fence is doing
#: something: a test that an index "does not break retrieval" is worthless if the
#: planner would not have chosen the index anyway.
UNFENCED = text(
    """
    SELECT id
    FROM memories
    WHERE run_id = :run_id AND agent_id = :agent_id
      AND valid_to IS NULL AND superseded_by IS NULL
    ORDER BY embedding <=> CAST(:vector AS halfvec(384))
    LIMIT 10
    """
)


async def test_the_fence_is_load_bearing(db: Database) -> None:
    """Without it, the planner reaches for the HNSW index on this very corpus.

    If this test ever fails it does not mean the fence became unnecessary — it
    means the corpus got too small for the planner to prefer the index, and the
    test above stopped proving anything. Fix it by growing the corpus, not by
    deleting this.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    embeddings = vectors(CORPUS, seed=17)
    await seed(db, scope, embeddings)
    parameters = {
        "run_id": scope.run_id,
        "agent_id": scope.agent_id,
        "vector": "[" + ",".join(repr(value) for value in embeddings[0]) + "]",
        "limit": 10,
    }

    async with db.session() as session:
        await session.execute(
            text(
                "CREATE INDEX ix_test_fence_hnsw ON memories USING hnsw "
                "(embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 100)"
            )
        )
        await session.execute(text("ANALYZE memories"))
        await session.commit()
    try:
        async with db.session() as session:
            unfenced = "\n".join(
                row[0]
                for row in (
                    await session.execute(text(f"EXPLAIN {UNFENCED.text}"), parameters)
                ).all()
            )
    finally:
        async with db.session() as session:
            await session.execute(text("DROP INDEX ix_test_fence_hnsw"))
            await session.commit()

    assert "hnsw" in unfenced.lower(), (
        "the planner declined the index even unfenced, so the corpus is too "
        f"small to prove anything:\n{unfenced}"
    )
