"""Index and query engineering for the memory store: build, measure, then choose.

The question 5.3 exists to answer is not "is HNSW fast" but **whether this
application needs it at all**. Every retrieval here is filtered to one agent in
one run, which at 50k rows is about a sixteenth of the table — three thousand
vectors. An exact scan over three thousand vectors may well beat an approximate
scan over fifty thousand, and if it does, the right index is the cheap B-tree on
the namespace and nothing else. So the benchmark measures the exact scan *first*,
before any vector index exists, and every approximate number is reported against
it.

What is measured, in this order per corpus size:

1. **Insert throughput** into an unindexed table.
2. **The exact baseline** — the real filtered query with no vector index, which
   is both the latency to beat and the ground truth for recall.
3. **HNSW build time and size**, at the default `maintenance_work_mem` and at a
   raised one, because an HNSW graph that outgrows that budget finishes its build
   on disk and the difference is not subtle.
4. **Recall against the exact answers and latency**, sweeping `hnsw.ef_search`
   over {20, 40, 80, 160} and `hnsw.iterative_scan` over off / relaxed_order.
   The filter is what makes iterative scan matter: HNSW walks its graph without
   knowing about `WHERE`, so a run that returns 40 candidates of which 37 belong
   to other agents has three rows to show for it.
5. **A partial HNSW index** over open memories only, against the full one.
6. **Full-text search** before and after the GIN index.
7. **`EXPLAIN (ANALYZE, BUFFERS)`** on the main query, to confirm with eyes
   rather than inference which index was used and what it cost.

    make bench-index            # needs `make up` and `make migrate`

Nothing here imports the application's repositories: the point is to measure the
database, and going through SQLAlchemy would add a layer whose cost is not the
subject. The query text below is the one Phase 6's retrieval will issue.
"""

from __future__ import annotations

import asyncio
import os
import statistics
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import asyncpg
import numpy as np
from app.core.config import Settings, get_settings

from scripts.synthetic import RARE_TERM, agent_ids, literal, rows, unit_vectors

SIZES = tuple(
    int(value) for value in os.environ.get("SIMUFISH_BENCH_SIZES", "1000,10000,50000").split(",")
)
EF_SEARCH = tuple(
    int(value) for value in os.environ.get("SIMUFISH_BENCH_EF", "20,40,80,160").split(",")
)
SCAN_MODES = ("off", "relaxed_order")
K = 10
LATENCY_QUERIES = 200
RECALL_QUERIES = 50
BUILD_MEMORY = "512MB"

#: The query Phase 6 will issue: one agent, one run, only what is still true,
#: nearest first. Everything measured here is measured on this.
MAIN_QUERY = f"""
    SELECT id
    FROM memories
    WHERE run_id = $2 AND agent_id = $3
      AND valid_to IS NULL AND superseded_by IS NULL
    ORDER BY embedding <=> $1::halfvec
    LIMIT {K}
"""

#: Keyword search over a whole run. The GIN index has the same question hanging
#: over it as HNSW: under a filter this selective there are only a couple of
#: thousand rows to scan, so it may be paying for nothing. Unscoped is where it
#: would earn its place, so both are measured.
UNSCOPED_FTS_QUERY = """
    SELECT id
    FROM memories
    WHERE run_id = $2
      AND search @@ websearch_to_tsquery('english', $1)
    ORDER BY ts_rank(search, websearch_to_tsquery('english', $1)) DESC
    LIMIT 10
"""

FTS_QUERY = """
    SELECT id
    FROM memories
    WHERE run_id = $2 AND agent_id = $3
      AND search @@ websearch_to_tsquery('english', $1)
    ORDER BY ts_rank(search, websearch_to_tsquery('english', $1)) DESC
    LIMIT 10
"""

#: The same query without the agent filter: a whole run at once. This is what
#: the decision inspector and any cross-agent analysis will issue, and it is the
#: access pattern an approximate index is actually built for — 50k candidates
#: rather than 2k. Measured alongside the scoped query because the two can want
#: opposite indexes, and only one of them is the common case.
UNSCOPED_QUERY = f"""
    SELECT id
    FROM memories
    WHERE run_id = $2
      AND valid_to IS NULL AND superseded_by IS NULL
    ORDER BY embedding <=> $1::halfvec
    LIMIT {K}
"""

#: The scoped query written so the planner **cannot** reach for a vector index:
#: `AS MATERIALIZED` forces the namespace restriction to be evaluated on its own,
#: and the ordering then happens over the handful of rows it produced. This
#: matters because the two access patterns want opposite things — if an HNSW
#: index is created for the unscoped search, nothing stops the planner choosing
#: it for the scoped one, where it returns a twentieth of the right answers. The
#: fix belongs in the query, which can state what it needs, rather than in the
#: index, which cannot.
SCOPED_EXACT_QUERY = f"""
    WITH scoped AS MATERIALIZED (
        SELECT id, embedding
        FROM memories
        WHERE run_id = $2 AND agent_id = $3
          AND valid_to IS NULL AND superseded_by IS NULL
    )
    SELECT id FROM scoped ORDER BY embedding <=> $1::halfvec LIMIT {K}
"""

INSERT = """
    INSERT INTO memories (
        id, run_id, agent_id, kind, text, embedding, embedding_model,
        importance, round, valid_from, valid_to, dedupe_key
    ) VALUES ($1,$2,$3,$4,$5,$6::halfvec,$7,$8,$9,$10,$11,$12)
"""


def dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


async def percentiles(call: Callable[[int], Awaitable[Any]], count: int) -> tuple[float, float]:
    """p50 and p95 in milliseconds over `count` calls."""
    timings = []
    for index in range(count):
        started = time.perf_counter()
        await call(index)
        timings.append((time.perf_counter() - started) * 1000)
    timings.sort()
    return statistics.median(timings), timings[int(len(timings) * 0.95)]


async def drop_vector_indexes(conn: asyncpg.Connection) -> None:
    """Every vector index, in one place.

    This exists because a section that inherited an index from the previous one
    produced a flatly impossible number — an "exact" scan of 140,000 vectors in
    1.2 ms — and reported it as a finding. Both the latency and the ground truth
    were coming from an approximate index that was never dropped.
    """
    for name in (
        "ix_memories_embedding_hnsw",
        "ix_memories_embedding_hnsw_open",
        # The GIN index is Alembic's, as of 0012. The benchmark builds its own to
        # time it, so it has to put the table back the way it found it or the
        # next `alembic upgrade` fails on a name that already exists.
        "ix_memories_search",
    ):
        await conn.execute(f"DROP INDEX IF EXISTS {name}")


async def plan_of(conn: asyncpg.Connection, query: str, *params: Any) -> str:
    """Which strategy the planner actually chose.

    Needed because a recall of 1.000 has two very different causes: an index that
    found everything, or a planner that declined the index and ran the exact scan.
    Reporting them as one number would turn the most important finding here into
    an invisible one.
    """
    plan = "\n".join(
        record["QUERY PLAN"] for record in await conn.fetch(f"EXPLAIN {query}", *params)
    )
    if "hnsw" in plan:
        return "hnsw"
    if "ix_memories_search" in plan:
        return "ix_memories_search"
    return "exact"


async def index_size(conn: asyncpg.Connection, name: str) -> str:
    return str(await conn.fetchval("SELECT pg_size_pretty(pg_relation_size($1::regclass))", name))


async def build(conn: asyncpg.Connection, statement: str, *, memory: str | None) -> float:
    """Create an index, returning seconds taken."""
    if memory is not None:
        await conn.execute(f"SET maintenance_work_mem = '{memory}'")
    else:
        await conn.execute("RESET maintenance_work_mem")
    started = time.perf_counter()
    await conn.execute(statement)
    return time.perf_counter() - started


async def load(conn: asyncpg.Connection, count: int, run_id: uuid.UUID) -> float:
    await conn.execute("TRUNCATE memories CASCADE")
    batch = list(rows(count, run_id))
    started = time.perf_counter()
    await conn.executemany(INSERT, batch)
    return time.perf_counter() - started


async def corpus_geometry(sample: int = 2000) -> str:
    """The corpus' own distance distribution, printed next to the real one so a
    drift in the generator is visible rather than assumed."""
    vectors = unit_vectors(sample, seed=1)
    distances = 1 - vectors @ vectors.T
    off = distances[~np.eye(sample, dtype=bool)]
    return (
        f"corpus all-pairs cosine distance: p1={np.percentile(off, 1):.3f} "
        f"p50={np.percentile(off, 50):.3f} p99={np.percentile(off, 99):.3f}  "
        "(measured on real bge-small text: 0.304 / 0.492 / 0.688)"
    )


async def crossover(conn: asyncpg.Connection, run_id: uuid.UUID, literals: Sequence[str]) -> None:
    """Where HNSW starts to earn its keep: one agent owning the whole corpus.

    The sweep above cannot separate two explanations of a poor recall — that
    approximate search is unsuited to this data, or that it is unsuited to a
    *filter* this selective. This does: with a single agent there is no filter to
    fight, so whatever HNSW is worth, it is worth it here. Reading the two
    together gives the row count per agent at which the exact scan stops winning,
    which is the number that decides when to revisit this.
    """
    print(
        f"\n{'=' * 78}\nOne agent owning everything — no filter for the index to fight\n{'=' * 78}"
    )
    print(
        f"{'rows':>9}{'exact p50':>12}{'ef':>7}{'hnsw p50':>11}"
        f"{'plan':>7}{'recall@10':>11}{'build':>9}"
    )
    print("-" * 66)
    for size in (10_000, 50_000, 200_000):
        await drop_vector_indexes(conn)
        await conn.execute("TRUNCATE memories CASCADE")
        # Inserted in chunks so a 200k corpus does not hold 200k formatted
        # vectors in memory at once.
        batch: list[tuple[object, ...]] = []
        for row in rows(size, run_id, seed=13):
            batch.append((*row[:2], "solo", *row[3:]))
            if len(batch) == 25_000:
                await conn.executemany(INSERT, batch)
                batch.clear()
        if batch:
            await conn.executemany(INSERT, batch)
        await conn.execute("ANALYZE memories")

        async def query(index: int) -> Any:
            return await conn.fetch(MAIN_QUERY, literals[index % len(literals)], run_id, "solo")

        e50, _ = await percentiles(query, 50)
        before = await plan_of(conn, MAIN_QUERY, literals[0], run_id, "solo")
        assert before == "exact", f"the baseline used {before}: an index was left behind"
        truth = [{record["id"] for record in await query(index)} for index in range(RECALL_QUERIES)]
        total = sum(len(ids) for ids in truth)

        build_seconds = await build(
            conn,
            "CREATE INDEX ix_memories_embedding_hnsw ON memories "
            "USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 100)",
            memory=BUILD_MEMORY,
        )
        await conn.execute("ANALYZE memories")
        for ef in EF_SEARCH:
            await conn.execute(f"SET hnsw.ef_search = {ef}")
            hits = 0
            for index in range(RECALL_QUERIES):
                hits += len({record["id"] for record in await query(index)} & truth[index])
            h50, _ = await percentiles(query, 50)
            chosen = await plan_of(conn, MAIN_QUERY, literals[0], run_id, "solo")
            print(
                f"{size:>9,}{e50:>10.1f}ms{ef:>7}{h50:>9.1f}ms{chosen:>7}"
                f"{hits / total:>11.3f}{build_seconds:>8.1f}s"
            )
    await conn.execute("RESET hnsw.ef_search")


async def main() -> None:
    settings: Settings = get_settings()
    conn: asyncpg.Connection = await asyncpg.connect(dsn(settings.database_url))
    run_id = uuid.uuid4()
    agents = agent_ids()
    queries = unit_vectors(max(LATENCY_QUERIES, RECALL_QUERIES), seed=99)
    literals = [literal(vector) for vector in queries]

    print(await corpus_geometry())
    version = await conn.fetchval(
        "SELECT extversion FROM pg_extension WHERE extname = $1", "vector"
    )
    print(f"pgvector {version}")

    for size in SIZES:
        print(f"\n{'=' * 78}\n{size:,} memories across {len(agents)} agents\n{'=' * 78}")
        await drop_vector_indexes(conn)

        elapsed = await load(conn, size, run_id)
        print(f"insert: {elapsed:.1f}s ({size / elapsed:,.0f} rows/s, one statement per row)")
        await conn.execute("ANALYZE memories")

        # --- 2. the baseline: no vector index at all --------------------------
        async def exact(index: int) -> Any:
            return await conn.fetch(
                MAIN_QUERY, literals[index % len(literals)], run_id, agents[index % len(agents)]
            )

        p50, p95 = await percentiles(exact, LATENCY_QUERIES)
        # The plan is printed for the baseline too, not only for the sweep: an
        # "exact" row that quietly used a leftover index is the one mistake that
        # invalidates every number derived from it.
        baseline_plan = await plan_of(conn, MAIN_QUERY, literals[0], run_id, agents[0])
        print(
            f"exact scan, namespace B-tree only:  p50 {p50:6.1f}ms  p95 {p95:6.1f}ms"
            f"   (plan: {baseline_plan})"
        )

        truth = []
        for index in range(RECALL_QUERIES):
            found = await exact(index)
            truth.append({record["id"] for record in found})

        async def exact_unscoped(index: int) -> Any:
            return await conn.fetch(UNSCOPED_QUERY, literals[index % len(literals)], run_id)

        u50, u95 = await percentiles(exact_unscoped, 50)
        unscoped_truth = [
            {record["id"] for record in await exact_unscoped(index)}
            for index in range(RECALL_QUERIES)
        ]
        print(f"exact scan, whole run (no agent filter): p50 {u50:6.1f}ms  p95 {u95:6.1f}ms")
        returned = statistics.mean(len(ids) for ids in truth)
        print(f"            {returned:.1f} rows returned on average (of {K} asked for)")

        # --- 3. HNSW build ----------------------------------------------------
        hnsw = (
            "CREATE INDEX ix_memories_embedding_hnsw ON memories "
            "USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 100)"
        )
        default_build = await build(conn, hnsw, memory=None)
        default_size = await index_size(conn, "ix_memories_embedding_hnsw")
        await conn.execute("DROP INDEX ix_memories_embedding_hnsw")
        raised_build = await build(conn, hnsw, memory=BUILD_MEMORY)
        print(
            f"HNSW build (m=16, ef_construction=100): {raised_build:.1f}s at "
            f"maintenance_work_mem={BUILD_MEMORY}, {default_build:.1f}s at the default "
            f"({default_build / raised_build:.1f}x), index {default_size}"
        )
        await conn.execute("ANALYZE memories")

        # --- 4. recall and latency against ef_search and iterative scan -------
        header = f"{'scan':<14}{'ef':>5}{'plan':>7}{'recall@10':>11}"
        print(f"\n{header}{'p50':>9}{'p95':>9}{'vs exact':>10}")
        print("-" * 65)
        for mode in SCAN_MODES:
            await conn.execute(f"SET hnsw.iterative_scan = {mode}")
            for ef in EF_SEARCH:
                await conn.execute(f"SET hnsw.ef_search = {ef}")

                async def approximate(index: int) -> Any:
                    return await conn.fetch(
                        MAIN_QUERY,
                        literals[index % len(literals)],
                        run_id,
                        agents[index % len(agents)],
                    )

                hits = 0
                total = 0
                for index in range(RECALL_QUERIES):
                    found = {record["id"] for record in await approximate(index)}
                    hits += len(found & truth[index])
                    total += len(truth[index])
                recall = hits / total if total else 1.0
                a50, a95 = await percentiles(approximate, LATENCY_QUERIES)
                chosen = await plan_of(conn, MAIN_QUERY, literals[0], run_id, agents[0])
                print(
                    f"{mode:<14}{ef:>5}{chosen:>7}{recall:>11.3f}"
                    f"{a50:>7.1f}ms{a95:>7.1f}ms{p50 / a50:>9.1f}x"
                )
        # Does the two-stage form hold its ground with an HNSW index sitting
        # there? If it does, the index can exist for the unscoped search without
        # endangering the scoped one.
        await conn.execute("SET hnsw.ef_search = 80")

        async def two_stage(index: int) -> Any:
            return await conn.fetch(
                SCOPED_EXACT_QUERY,
                literals[index % len(literals)],
                run_id,
                agents[index % len(agents)],
            )

        hits = 0
        for index in range(RECALL_QUERIES):
            hits += len({record["id"] for record in await two_stage(index)} & truth[index])
        t50, t95 = await percentiles(two_stage, LATENCY_QUERIES)
        chosen = await plan_of(conn, SCOPED_EXACT_QUERY, literals[0], run_id, agents[0])
        print(
            f"\nscoped via MATERIALIZED CTE, HNSW present: plan {chosen}, "
            f"recall {hits / sum(len(ids) for ids in truth):.3f}, "
            f"p50 {t50:.1f}ms p95 {t95:.1f}ms"
        )
        await conn.execute("RESET hnsw.ef_search")

        print(f"\n{'whole run':<14}{'ef':>5}{'plan':>7}{'recall@10':>11}{'p50':>9}{'vs exact':>10}")
        print("-" * 56)
        await conn.execute("SET hnsw.iterative_scan = off")
        for ef in EF_SEARCH:
            await conn.execute(f"SET hnsw.ef_search = {ef}")

            async def unscoped(index: int) -> Any:
                return await conn.fetch(UNSCOPED_QUERY, literals[index % len(literals)], run_id)

            hits = 0
            for index in range(RECALL_QUERIES):
                found = {record["id"] for record in await unscoped(index)}
                hits += len(found & unscoped_truth[index])
            total = sum(len(ids) for ids in unscoped_truth)
            n50, _ = await percentiles(unscoped, LATENCY_QUERIES)
            chosen = await plan_of(conn, UNSCOPED_QUERY, literals[0], run_id)
            print(f"{'':<14}{ef:>5}{chosen:>7}{hits / total:>11.3f}{n50:>7.1f}ms{u50 / n50:>9.1f}x")
        await conn.execute("RESET hnsw.iterative_scan")
        await conn.execute("RESET hnsw.ef_search")

        # --- 5. a partial index over what retrieval actually reads ------------
        if size == SIZES[-1]:
            partial = (
                "CREATE INDEX ix_memories_embedding_hnsw_open ON memories "
                "USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 100) "
                "WHERE valid_to IS NULL AND superseded_by IS NULL"
            )
            await conn.execute("DROP INDEX ix_memories_embedding_hnsw")
            partial_build = await build(conn, partial, memory=BUILD_MEMORY)
            partial_size = await index_size(conn, "ix_memories_embedding_hnsw_open")
            await conn.execute("ANALYZE memories")
            await conn.execute("SET hnsw.ef_search = 80")
            await conn.execute("SET hnsw.iterative_scan = relaxed_order")

            async def over_partial(index: int) -> Any:
                return await conn.fetch(
                    MAIN_QUERY,
                    literals[index % len(literals)],
                    run_id,
                    agents[index % len(agents)],
                )

            hits = 0
            for index in range(RECALL_QUERIES):
                hits += len({record["id"] for record in await over_partial(index)} & truth[index])
            total = sum(len(ids) for ids in truth)
            q50, q95 = await percentiles(over_partial, LATENCY_QUERIES)
            print(
                f"\npartial HNSW (open rows only): built {partial_build:.1f}s, "
                f"{partial_size} vs {default_size} full; recall {hits / total:.3f}, "
                f"p50 {q50:.1f}ms p95 {q95:.1f}ms"
            )

            # --- 7. the plan, read rather than inferred ----------------------
            print("\nEXPLAIN (ANALYZE, BUFFERS) on the main query, ef_search=80, relaxed_order:")
            plan = await conn.fetch(
                f"EXPLAIN (ANALYZE, BUFFERS) {MAIN_QUERY}", literals[0], run_id, agents[0]
            )
            for record in plan:
                print(f"  {record['QUERY PLAN']}")
            await conn.execute("RESET hnsw.ef_search")
            await conn.execute("RESET hnsw.iterative_scan")

        # --- 6. full-text search, before and after GIN ------------------------
        # Two terms, because they ask different questions of the index. "price
        # moved" is in nearly every row, so a lookup saves nothing and the work
        # is all ranking; the rare term is in one row in five hundred, which is
        # what GIN is for.
        async def fts(index: int) -> Any:
            return await conn.fetch(FTS_QUERY, "price moved", run_id, agents[index % len(agents)])

        async def fts_rare(index: int) -> Any:
            return await conn.fetch(FTS_QUERY, RARE_TERM, run_id, agents[index % len(agents)])

        async def fts_unscoped(index: int) -> Any:
            return await conn.fetch(UNSCOPED_FTS_QUERY, "price moved", run_id)

        async def fts_unscoped_rare(index: int) -> Any:
            return await conn.fetch(UNSCOPED_FTS_QUERY, RARE_TERM, run_id)

        before = {
            "one agent, common term": (await percentiles(fts, 50))[0],
            "one agent, rare term": (await percentiles(fts_rare, 50))[0],
            "whole run, common term": (await percentiles(fts_unscoped, 20))[0],
            "whole run, rare term": (await percentiles(fts_unscoped_rare, 20))[0],
        }
        gin_build = await build(
            conn,
            "CREATE INDEX ix_memories_search ON memories USING gin (search)",
            memory=BUILD_MEMORY,
        )
        await conn.execute("ANALYZE memories")
        after = {
            "one agent, common term": (await percentiles(fts, 50))[0],
            "one agent, rare term": (await percentiles(fts_rare, 50))[0],
            "whole run, common term": (await percentiles(fts_unscoped, 20))[0],
            "whole run, rare term": (await percentiles(fts_unscoped_rare, 20))[0],
        }
        plans = {
            "one agent, common term": await plan_of(
                conn, FTS_QUERY, "price moved", run_id, agents[0]
            ),
            "one agent, rare term": await plan_of(conn, FTS_QUERY, RARE_TERM, run_id, agents[0]),
            "whole run, common term": await plan_of(
                conn, UNSCOPED_FTS_QUERY, "price moved", run_id
            ),
            "whole run, rare term": await plan_of(conn, UNSCOPED_FTS_QUERY, RARE_TERM, run_id),
        }
        matches = await conn.fetchval(
            "SELECT count(*) FROM memories WHERE search @@ websearch_to_tsquery('english', $1)",
            RARE_TERM,
        )
        print(f"\n{'full-text search':<26}{'no GIN':>10}{'with GIN':>11}{'uses GIN':>11}")
        print("-" * 58)
        for label, cold in before.items():
            print(
                f"{label:<26}{cold:>8.1f}ms{after[label]:>9.1f}ms"
                f"{plans[label] == 'ix_memories_search'!s:>11}"
            )
        print(
            f"GIN built in {gin_build:.1f}s, {await index_size(conn, 'ix_memories_search')}; "
            f"the rare term matches {matches} of {size:,} rows"
        )

    if os.environ.get("SIMUFISH_BENCH_CROSSOVER", "1") == "1":
        await crossover(conn, run_id, literals)
    # The benchmark leaves no indexes and no rows behind: the next `make migrate`
    # has to find the schema exactly as Alembic believes it to be.
    await drop_vector_indexes(conn)
    await conn.execute("TRUNCATE memories CASCADE")
    await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
