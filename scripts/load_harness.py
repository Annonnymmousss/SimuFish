"""Load and correctness at 50k memories: throughput, p95, leakage, replay.

This drives the **real write path** rather than inserting rows directly. That is
the whole value of it: a harness that bulk-inserts into `memories` would measure
Postgres, which 5.3 already measured, while this measures the thing the
simulation will actually run — the audience rule fanning one event out to sixteen
agents, deterministic compression, per-archetype scoring, chunked inserts, and
one transaction per round.

Two substitutions, both deliberate and both stated in the output:

* **The scorer is the heuristic, not a model.** 50k memories would otherwise be
  thousands of scoring calls, which is neither affordable on a free tier nor the
  thing being measured. Using the budget-exhausted fallback has a side benefit:
  this is the only place that path runs at scale.
* **The embedder is the synthetic corpus, not fastembed.** Real embedding of 50k
  texts takes about 130 seconds at the throughput 5.2 measured, and it would
  dominate a number meant to describe storage. The vectors still come from
  `scripts/synthetic.unit_vectors`, whose distance distribution is fitted to real
  `bge-small` output, so the retrieval latency measured here is over a realistic
  geometry rather than over noise.

Reconciliation is off for the same reason as the scorer — it is one model call
per candidate memory — so what this does *not* cover is judgement quality. That
is an eval, and it belongs with Phase 8's.

    make load-test                  # needs `make up` and `make migrate`
    make load-test ARGS="--memories 5000"

Exits non-zero if any assertion fails, so it can be a gate rather than a report.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from collections.abc import Sequence
from uuid import UUID, uuid4

from app.agents.importance import heuristic
from app.core.config import Settings, get_settings
from app.domain.memory import MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.memory.write import MemoryStore, MemoryWriter, Scored
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from scripts.synthetic import (
    AGENTS,
    MEMORIES_PER_EVENT,
    ROUNDS,
    events_for_round,
    roster,
    unit_vectors,
)

TARGET_MEMORIES = 50_000
RETRIEVAL_QUERIES = 200
#: The roadmap's bar for a single agent's retrieval, locally.
P95_BUDGET_MS = 150.0


class HeuristicScorer:
    """The budget-exhausted path, run at scale."""

    async def score(self, archetype: str, observations: Sequence[str]) -> list[Scored]:
        return [heuristic(text) for text in observations]


class CorpusEmbedder:
    """Vectors from the fitted synthetic corpus, assigned per distinct text.

    Not a model: see the module docstring. The geometry is the measured one, so
    the retrieval numbers below are over realistically-packed vectors rather than
    over near-orthogonal noise, which would make any nearest-neighbour search
    look better than it is.
    """

    model = "synthetic-bge-small"

    def __init__(self, capacity: int) -> None:
        self._vectors = unit_vectors(capacity, seed=5)
        self._seen: dict[str, int] = {}

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for value in texts:
            index = self._seen.setdefault(value, len(self._seen)) % len(self._vectors)
            out.append([float(component) for component in self._vectors[index]])
        return out


async def load(
    db: Database,
    *,
    run_id: UUID,
    rounds: int,
    events_per_round: int,
    people: dict[str, str],
    embedder: CorpusEmbedder,
) -> tuple[int, float, list[float]]:
    """Write every round through the real path. Returns written, seconds, per-round seconds."""
    scorer = HeuristicScorer()
    written = 0
    per_round = []
    started = time.perf_counter()
    for round_number in range(1, rounds + 1):
        events = events_for_round(round_number, count=events_per_round, agents=list(people))
        round_started = time.perf_counter()
        # One transaction per round, exactly as `MemoryService` does it.
        async with db.session() as session:

            def store_for(scope: MemoryScope, session: AsyncSession = session) -> MemoryStore:
                return MemoryRepository(session, scope)

            writer = MemoryWriter(store_for, embedder=embedder, scorer=scorer, reconciler=None)
            result = await writer.write_round(
                run_id=run_id,
                round_number=round_number,
                events=events,
                roster=people,
            )
            await session.commit()
        per_round.append(time.perf_counter() - round_started)
        written += result.written
        if round_number % 5 == 0 or round_number == rounds:
            rate = written / (time.perf_counter() - started)
            print(f"  round {round_number:>3}: {written:>7,} memories, {rate:>7,.0f}/s", flush=True)
    return written, time.perf_counter() - started, per_round


async def check_no_leakage(db: Database, *, run_id: UUID, people: dict[str, str]) -> list[str]:
    """Every agent, two ways: what it can see, and what it cannot.

    The first half — "every row this repository returns belongs to this agent" —
    is the weaker check: a filter that works is expected to produce only owned
    rows. The second half is the one that matters, because it asks for another
    agent's row **by primary key**, which is how a filter gets bypassed in
    practice.
    """
    failures = []
    async with db.session() as session:
        owned: dict[str, list[UUID]] = {}
        for agent_id in people:
            scope = MemoryScope(run_id=run_id, agent_id=agent_id)
            repository = MemoryRepository(session, scope)
            rows = await repository.as_of(ROUNDS, limit=100_000)
            owned[agent_id] = [memory.id for memory in rows]
            wrong = [memory.agent_id for memory in rows if memory.agent_id != agent_id]
            if wrong:
                failures.append(f"{agent_id} could see rows owned by {sorted(set(wrong))}")

        for agent_id in people:
            repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id=agent_id))
            for other, ids in owned.items():
                if other == agent_id or not ids:
                    continue
                # One id per other agent, fetched by primary key.
                if await repository.get(ids[0]) is not None:
                    failures.append(f"{agent_id} read {other}'s row by id")
    return failures


async def check_replay(
    db: Database,
    *,
    run_id: UUID,
    rounds: int,
    events_per_round: int,
    people: dict[str, str],
    embedder: CorpusEmbedder,
    before: int,
) -> list[str]:
    """Run every round a second time and insist nothing is written."""
    failures = []
    written, _, _ = await load(
        db,
        run_id=run_id,
        rounds=rounds,
        events_per_round=events_per_round,
        people=people,
        embedder=embedder,
    )
    if written:
        failures.append(f"a full replay wrote {written} memories; it must write none")
    after = await total_rows(db, run_id)
    if after != before:
        failures.append(f"row count moved from {before} to {after} on replay")
    return failures


async def total_rows(db: Database, run_id: UUID) -> int:
    async with db.session() as session:
        return int(
            (
                await session.execute(
                    text("SELECT count(*) FROM memories WHERE run_id = :run_id"),
                    {"run_id": run_id},
                )
            ).scalar_one()
        )


async def retrieval_latency(
    db: Database, *, run_id: UUID, people: dict[str, str], embedder: CorpusEmbedder
) -> tuple[float, float, float]:
    """p50 / p95 / max for a single agent's nearest-neighbour query, in ms."""
    queries = unit_vectors(RETRIEVAL_QUERIES, seed=909)
    agents = list(people)
    timings = []
    async with db.session() as session:
        for index in range(RETRIEVAL_QUERIES):
            repository = MemoryRepository(
                session,
                MemoryScope(run_id=run_id, agent_id=agents[index % len(agents)]),
            )
            vector = [float(value) for value in queries[index]]
            started = time.perf_counter()
            await repository.nearest(vector, limit=10)
            timings.append((time.perf_counter() - started) * 1000)
    timings.sort()
    return statistics.median(timings), timings[int(len(timings) * 0.95)], timings[-1]


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--memories", type=int, default=TARGET_MEMORIES)
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    parser.add_argument("--agents", type=int, default=AGENTS)
    parser.add_argument("--keep", action="store_true", help="leave the rows behind")
    arguments = parser.parse_args()

    settings: Settings = get_settings()
    people = roster(arguments.agents)
    # Worked backwards from the target: a public event becomes one memory per
    # agent, a private one becomes one, a dm becomes two.
    events_per_round = max(1, round(arguments.memories / arguments.rounds / MEMORIES_PER_EVENT))
    print(
        f"{arguments.memories:,} memories: {arguments.rounds} rounds x "
        f"{events_per_round} events x ~{MEMORIES_PER_EVENT:.1f} memories/event, "
        f"{len(people)} agents over {len(set(people.values()))} archetypes"
    )

    db = Database(settings.database_url, pool_size=4, max_overflow=0)
    embedder = CorpusEmbedder(capacity=4_000)
    run_id = uuid4()
    failures: list[str] = []
    try:
        written, seconds, per_round = await load(
            db,
            run_id=run_id,
            rounds=arguments.rounds,
            events_per_round=events_per_round,
            people=people,
            embedder=embedder,
        )
        print(
            f"\nwrote {written:,} memories in {seconds:.1f}s "
            f"({written / seconds:,.0f}/s through the full write path); "
            f"a round took {statistics.median(per_round) * 1000:.0f}ms median, "
            f"{max(per_round) * 1000:.0f}ms worst"
        )

        # The pitfall: without this the planner is working from statistics
        # gathered when the table was empty, and 5.3's measurements showed it
        # choosing differently once it knows the row count.
        async with db.session() as session:
            await session.execute(text("ANALYZE memories"))
            await session.commit()

        p50, p95, worst = await retrieval_latency(
            db, run_id=run_id, people=people, embedder=embedder
        )
        print(
            f"single-agent retrieval: p50 {p50:.1f}ms, p95 {p95:.1f}ms, max {worst:.1f}ms "
            f"(budget {P95_BUDGET_MS:.0f}ms)"
        )
        if p95 > P95_BUDGET_MS:
            failures.append(f"p95 retrieval {p95:.1f}ms exceeds the {P95_BUDGET_MS:.0f}ms budget")

        print("\nchecking for cross-agent leakage...", flush=True)
        leaks = await check_no_leakage(db, run_id=run_id, people=people)
        failures.extend(leaks)
        print(f"  {len(people)} agents checked, {len(leaks)} leaks")

        print("replaying every round...", flush=True)
        before = await total_rows(db, run_id)
        replay = await check_replay(
            db,
            run_id=run_id,
            rounds=arguments.rounds,
            events_per_round=events_per_round,
            people=people,
            embedder=embedder,
            before=before,
        )
        failures.extend(replay)
        print(f"  {before:,} rows before and after, {len(replay)} problems")
    finally:
        if not arguments.keep:
            async with db.session() as session:
                await session.execute(
                    text("DELETE FROM memories WHERE run_id = :run_id"), {"run_id": run_id}
                )
                await session.commit()
        await db.dispose()

    if failures:
        print("\nFAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("\nall assertions passed")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
