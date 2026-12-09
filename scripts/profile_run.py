"""Profile one full simulation run: round latency, SQL per round, loop stalls, memory.

Everything the application runs is real — Postgres, the referee, the execution
graph and its checkpoints, deliberation with hybrid retrieval, the local
embedder and cross-encoder, broadcast memory writes and importance scoring —
except the language models, which are in-process stubs. A provider call is a
network wait the event loop spends idle; it would add latency without
telling us anything about our own code, and it would spend free-tier quota.

The persona stub posts when the prompt offers credible evidence, citing the
first evidence tag, so every round writes memories that later rounds
retrieve. Without that, retrieval would search an empty index and the
profile would flatter the hot path.

Measured:
- **Round latency**: wall time between consecutive `round_done` stream rows.
- **SQL**: every statement through the application's engine, grouped by
  shape (literal lists collapsed), with counts per round. A shape executed
  far more often than there are agents is an N+1 candidate. LangGraph's
  checkpointer uses its own psycopg pool and is not in these numbers; its
  cost was measured separately by `make bench-durability`.
- **Loop stalls**: a heartbeat sleeps 10 ms and records how late it woke.
  Lateness is time something held the event loop without awaiting — a
  blocking call. `--debug-asyncio` additionally names the slow callbacks,
  at the price of asyncio's debug-mode overhead.
- **Memory**: resident-set peak after model loading and at the end.
- **Plans**: `EXPLAIN (ANALYZE, BUFFERS)` for the costliest SELECT shapes,
  run with the parameters they were first executed with, after `ANALYZE`.

Usage: `make profile-run ARGS="--rounds 20 --write docs/results/performance.md"`.
The run, its world (if this script seeded it), memories and checkpoints are
deleted afterwards unless `--keep`.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import logging
import os
import re
import resource
import statistics
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app.agents.graph.checkpointer import checkpointer
from app.core.config import Settings
from app.domain.halting import HaltingConfig
from app.domain.stream import StreamMessage
from app.infra.db import Base, Database
from app.infra.event_bus import RunEventBus
from app.infra.models import RefereeRunRow, WorldRow
from app.infra.repositories.embedding_cache import PostgresEmbeddingCache
from app.infra.repositories.stream import StreamRepository
from app.llm.budget import BudgetGuard
from app.llm.registry import TASK_MODELS
from app.memory.embeddings import build_embedder
from app.memory.rerank import build_reranker
from app.services.broadcast import BroadcastService
from app.services.deliberation import DeliberationService
from app.services.memory import MemoryService
from app.services.personas import ScopedPersonaMemory
from app.services.runs import RunService
from app.services.semantic import SemanticMemoryService
from langchain_core.messages import AIMessage
from sqlalchemy import delete, event, text

_EVIDENCE = re.compile(r"credibility threshold: ([^\n]*)")
_ACTIONS = re.compile(r"actions remaining after the code risk gate: ([^\n]*)")
_PLACEHOLDERS = re.compile(r"(\$\d+(::[A-Z_\[\]]+)?)(\s*,\s*\$\d+(::[A-Z_\[\]]+)?)+")
_SPACE = re.compile(r"\s+")


def shape(statement: str) -> str:
    """One key per statement shape: expanded IN-lists and whitespace collapsed."""
    return _SPACE.sub(" ", _PLACEHOLDERS.sub("$n...", statement)).strip()


def percentile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[index]


def rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes, Linux kilobytes.
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


def current_rss_mb() -> float:
    """Resident set size now (the peak alone cannot show growth)."""
    try:
        import subprocess

        out = subprocess.run(
            ["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True
        )
        return int(out.stdout.strip()) / 1024
    except (OSError, ValueError):
        return 0.0


@dataclass
class Statement:
    count: int = 0
    seconds: float = 0.0
    example: tuple[str, Any] | None = None


@dataclass
class Profile:
    statements: dict[str, Statement] = field(default_factory=lambda: defaultdict(Statement))
    per_round: list[Counter[str]] = field(default_factory=lambda: [Counter()])
    round_seconds: list[float] = field(default_factory=list)
    stalls: list[float] = field(default_factory=list)
    rss_series: list[float] = field(default_factory=list)
    gc_pauses: list[tuple[int, float]] = field(default_factory=list)
    sql_seconds: list[float] = field(default_factory=lambda: [0.0])


@contextmanager
def capture_sql(db: Database, profile: Profile) -> Iterator[None]:
    engine = db.engine.sync_engine

    def before(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: Any
    ) -> None:
        conn.info.setdefault("profile_start", []).append(time.perf_counter())

    def after(conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: Any) -> None:
        elapsed = time.perf_counter() - conn.info["profile_start"].pop()
        key = shape(statement)
        record = profile.statements[key]
        record.count += 1
        record.seconds += elapsed
        if record.example is None and not many:
            record.example = (statement, params)
        profile.per_round[-1][key] += 1
        profile.sql_seconds[-1] += elapsed

    event.listen(engine, "before_cursor_execute", before)
    event.listen(engine, "after_cursor_execute", after)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", before)
        event.remove(engine, "after_cursor_execute", after)


@contextmanager
def time_gc(profile: Profile) -> Iterator[None]:
    """Garbage-collector pauses also hold the loop; they are not a blocking call."""
    started: list[float] = []

    def callback(phase: str, info: dict[str, int]) -> None:
        if phase == "start":
            started.append(time.perf_counter())
        elif started:
            profile.gc_pauses.append((info["generation"], time.perf_counter() - started.pop()))

    gc.callbacks.append(callback)
    try:
        yield
    finally:
        gc.callbacks.remove(callback)


@contextmanager
def time_rounds(profile: Profile) -> Iterator[None]:
    original = StreamRepository.append
    last = [time.perf_counter()]

    async def append(self: StreamRepository, messages: Sequence[StreamMessage]) -> None:
        await original(self, messages)
        if any(m.kind == "round_done" for m in messages):
            profile.rss_series.append(current_rss_mb())
            profile.sql_seconds.append(0.0)
            now = time.perf_counter()
            profile.round_seconds.append(now - last[0])
            profile.per_round.append(Counter())
            last[0] = now

    StreamRepository.append = append  # type: ignore[method-assign]
    try:
        yield
    finally:
        StreamRepository.append = original  # type: ignore[method-assign]


async def heartbeat(profile: Profile, interval: float = 0.01) -> None:
    loop = asyncio.get_running_loop()
    while True:
        start = loop.time()
        await asyncio.sleep(interval)
        profile.stalls.append(max(0.0, loop.time() - start - interval))


class _SlowCallbacks(logging.Handler):
    """Collects asyncio debug mode's "Executing <callback> took N seconds" warnings."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.seen: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith("Executing"):
            self.seen.append(message[:200] + " … " + message[-120:])


def install_stub_persona() -> None:
    """Persona: post when credible evidence is offered, citing it; otherwise wait."""
    from tests.unit import test_llm_router

    original = test_llm_router.ScriptedModel.ainvoke

    async def ainvoke(self: Any, messages: list[Any], **kwargs: Any) -> Any:
        prompt = "\n".join(str(getattr(m, "content", m)) for m in messages)
        if "choose exactly one action: ADD, UPDATE, DELETE or NOOP" in prompt:
            self.calls += 1
            added = {"decision": "ADD", "reason": "Stub: a new observation, kept alongside."}
            return AIMessage(content=json.dumps(added))
        if self.model != TASK_MODELS["persona_turn"]:
            return await original(self, messages, **kwargs)
        self.calls += 1
        found = _EVIDENCE.search(prompt)
        tags = [t.strip() for t in (found.group(1) if found else "").split(",") if t.strip()]
        allowed = _ACTIONS.search(prompt)
        can_post = allowed is not None and "post" in {
            a.strip() for a in allowed.group(1).split(",")
        }
        body: dict[str, Any]
        if tags and can_post:
            body = {
                "action": "post",
                "reason": f"Sharing what the strongest evidence [{tags[0]}] suggests.",
                "content": "Watching the vendor closely after recent moves.",
                "citations": tags[:1],
            }
        else:
            body = {"action": "wait", "reason": "Holding until there is credible evidence."}
        return AIMessage(content=json.dumps(body))

    test_llm_router.ScriptedModel.ainvoke = ainvoke  # type: ignore[method-assign]


async def explain(db: Database, profile: Profile, limit: int) -> list[dict[str, Any]]:
    tables = sorted(t.name for t in Base.metadata.sorted_tables)
    async with db.engine.connect() as conn:
        for table in tables:
            await conn.execute(text(f'ANALYZE "{table}"'))
        await conn.commit()
    selects = sorted(
        (
            (key, record)
            for key, record in profile.statements.items()
            if key.lstrip("(").upper().startswith(("SELECT", "WITH")) and record.example
        ),
        key=lambda item: item[1].seconds,
        reverse=True,
    )[:limit]
    plans = []
    for key, record in selects:
        assert record.example is not None
        statement, params = record.example
        async with db.engine.connect() as conn:
            result = await conn.exec_driver_sql(
                f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {statement}", params
            )
            plan = result.scalar_one()
            # Dev tables are small enough that a sequential scan is the right
            # plan today. Forbidding it asks the other question: is there an
            # index the planner could use once the table is large?
            await conn.exec_driver_sql("SET LOCAL enable_seqscan = off")
            forced = (
                await conn.exec_driver_sql(f"EXPLAIN (FORMAT JSON) {statement}", params)
            ).scalar_one()
            await conn.rollback()
        root = (json.loads(plan) if isinstance(plan, str) else plan)[0]
        at_scale = (json.loads(forced) if isinstance(forced, str) else forced)[0]
        plans.append(
            {
                "shape": key,
                "count": record.count,
                "total_ms": record.seconds * 1000,
                "execution_ms": root["Execution Time"],
                "planning_ms": root["Planning Time"],
                "nodes": sorted(_nodes(root["Plan"])),
                "without_seqscan": sorted(_nodes(at_scale["Plan"])),
            }
        )
    return plans


def _nodes(node: dict[str, Any]) -> set[str]:
    label = node["Node Type"]
    if "Relation Name" in node:
        label += f" on {node['Relation Name']}"
    if "Index Name" in node:
        label += f" using {node['Index Name']}"
    found = {label}
    for child in node.get("Plans", []):
        found |= _nodes(child)
    return found


async def cleanup(db: Database, settings: Settings, run_id: UUID, world_id: UUID | None) -> None:
    async with db.session() as session:
        await session.execute(delete(RefereeRunRow).where(RefereeRunRow.run_id == run_id))
        for table in Base.metadata.sorted_tables:
            if "run_id" in table.c and table.name != "referee_runs":
                await session.execute(delete(table).where(table.c.run_id == run_id))
        if world_id is not None:
            await session.execute(delete(WorldRow).where(WorldRow.id == world_id))
        await session.commit()
    async with checkpointer(settings) as saver:
        await saver.adelete_thread(f"simulation:{run_id}")


async def profile_run(args: argparse.Namespace) -> dict[str, Any]:
    from tests.integration.test_broadcast import pipeline_for
    from tests.integration.test_run_controls import add_world
    from tests.unit.test_referee import config

    install_stub_persona()
    settings = Settings()
    db = Database(settings.database_url)
    profile = Profile()
    run = config(seed=args.seed).model_copy(update={"run_id": uuid4()})
    seeded_world: UUID | None = None
    try:
        async with db.session() as session:
            if await session.get(WorldRow, run.world.id) is None:
                seeded_world = run.world.id
        if seeded_world is not None:
            await add_world(db)
        pipeline, _ = pipeline_for(db)
        pipeline.router._budget = BudgetGuard(pipeline.router.ledger, ceiling=50_000_000)
        registry = pipeline.router._pool.registry
        registry._specs = {
            name: replace(spec, rpm=100_000, tpm=1_000_000_000, rpd=100_000)
            for name, spec in registry._specs.items()
        }
        embedder = await build_embedder(settings, cache=PostgresEmbeddingCache(db))
        reranker = await build_reranker(settings)
        if args.gc_freeze:
            gc.collect()
            gc.freeze()
        baseline_mb = rss_mb()
        memory = MemoryService(db, pipeline, embedder=embedder)
        bus = RunEventBus()
        async with checkpointer(settings) as saver:
            service = RunService(
                db,
                pipeline,
                DeliberationService(
                    pipeline,
                    lambda scope: ScopedPersonaMemory(
                        db, pipeline, embedder, scope, reranker=reranker
                    ),
                ),
                BroadcastService(db, pipeline, memory),
                saver,
                bus=bus,
                semantic=SemanticMemoryService(db, pipeline, embedder=embedder),
                memory_runtime={"retrieval": "hybrid"},
            )
            await service.register(
                run, halting=HaltingConfig(max_rounds=args.rounds, convergence=False)
            )
            pulse = asyncio.create_task(heartbeat(profile))
            started = time.perf_counter()
            with capture_sql(db, profile), time_rounds(profile), time_gc(profile):
                report = await service.work(run.run_id)
            wall = time.perf_counter() - started
            pulse.cancel()
            await service.close()
            bus.close()
            plans = await explain(db, profile, args.explain)
            async with db.session() as session:
                memories = (
                    await session.execute(
                        text("SELECT count(*) FROM memories WHERE run_id = :run"),
                        {"run": run.run_id},
                    )
                ).scalar_one()
        status = report.execution.status
        if not args.keep:
            await cleanup(db, settings, run.run_id, seeded_world)
    finally:
        await db.dispose()

    rounds = profile.round_seconds
    per_round_sql = [sum(c.values()) for c in profile.per_round[: len(rounds)]]
    total = sum(r.count for r in profile.statements.values())
    repeated = sorted(
        (
            {
                "shape": key,
                "per_round_max": max(c[key] for c in profile.per_round[: len(rounds)]),
                "count": record.count,
                "total_ms": record.seconds * 1000,
            }
            for key, record in profile.statements.items()
        ),
        key=lambda item: int(item["count"]),  # type: ignore[call-overload]
        reverse=True,
    )
    return {
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "status": status,
        "rounds": len(rounds),
        "agents": len(run.world.agent_profiles),
        "memories_written": memories,
        "wall_seconds": wall,
        "round_ms": {
            "p50": percentile(rounds, 0.5) * 1000,
            "p95": percentile(rounds, 0.95) * 1000,
            "max": max(rounds, default=0) * 1000,
            "mean": statistics.fmean(rounds) * 1000 if rounds else 0.0,
            "first": rounds[0] * 1000 if rounds else 0.0,
            "last": rounds[-1] * 1000 if rounds else 0.0,
            "series": [round(r * 1000, 1) for r in rounds],
        },
        "sql": {
            "statements": total,
            "shapes": len(profile.statements),
            "seconds": sum(r.seconds for r in profile.statements.values()),
            "per_round_p50": percentile(per_round_sql, 0.5),
            "seconds_series": [round(v * 1000, 1) for v in profile.sql_seconds[: len(rounds)]],
            "per_round_max": max(per_round_sql, default=0),
            "first_round": per_round_sql[0] if per_round_sql else 0,
            "last_round": per_round_sql[-1] if per_round_sql else 0,
            "top_by_count": repeated[:12],
        },
        "loop_stall_ms": {
            "p50": percentile(profile.stalls, 0.5) * 1000,
            "p99": percentile(profile.stalls, 0.99) * 1000,
            "max": max(profile.stalls, default=0) * 1000,
            "over_50ms": sum(s > 0.05 for s in profile.stalls),
            "samples": len(profile.stalls),
        },
        "gc_pause_ms": {
            "collections": len(profile.gc_pauses),
            "gen2": sum(1 for g, _ in profile.gc_pauses if g == 2),
            "max": max((p for _, p in profile.gc_pauses), default=0) * 1000,
            "over_50ms": sum(1 for _, p in profile.gc_pauses if p > 0.05),
        },
        "memory_mb": {
            "after_model_load": baseline_mb,
            "peak": rss_mb(),
            "rss_first_round": profile.rss_series[0] if profile.rss_series else 0.0,
            "rss_last_round": profile.rss_series[-1] if profile.rss_series else 0.0,
            "rss_series": [round(v) for v in profile.rss_series],
        },
        "plans": plans,
    }


def markdown(result: dict[str, Any]) -> str:
    r, s, stall, mem = (
        result["round_ms"],
        result["sql"],
        result["loop_stall_ms"],
        result["memory_mb"],
    )
    lines = [
        f"### Profile · {result['measured_at']}",
        "",
        f"{result['rounds']} rounds, {result['agents']} agents, {result['memories_written']}"
        f" memories written, status `{result['status']}`, {result['wall_seconds']:.1f} s wall.",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Round latency p50 / p95 / max | {r['p50']:.0f} / {r['p95']:.0f} / {r['max']:.0f} ms |",
        f"| First / last round | {r['first']:.0f} / {r['last']:.0f} ms |",
        f"| SQL statements (shapes) | {s['statements']} ({s['shapes']}) |",
        f"| SQL per round p50 / max | {s['per_round_p50']:.0f} / {s['per_round_max']} |",
        f"| SQL time | {s['seconds']:.2f} s |",
        f"| Loop stall p99 / max | {stall['p99']:.1f} / {stall['max']:.1f} ms |",
        f"| Stalls over 50 ms | {stall['over_50ms']} of {stall['samples']} |",
        f"| RSS after model load / peak | {mem['after_model_load']:.0f} / {mem['peak']:.0f} MB |",
        "",
        "| Most executed statement shapes | Count | Max per round | Total ms |",
        "|---|---|---|---|",
    ]
    for item in s["top_by_count"][:8]:
        lines.append(
            f"| `{item['shape'][:90]}` | {item['count']} | {item['per_round_max']}"
            f" | {item['total_ms']:.0f} |"
        )
    lines += [
        "",
        "| Costliest SELECTs | Count | Exec ms | Scans with seqscan disabled |",
        "|---|---|---|---|",
    ]
    for plan in result["plans"]:
        nodes = "; ".join(n for n in plan["without_seqscan"] if "Scan on" in n)
        lines.append(
            f"| `{plan['shape'][:70]}` | {plan['count']} | {plan['execution_ms']:.2f} | {nodes} |"
        )
    return "\n".join(lines) + "\n"


async def main(args: argparse.Namespace) -> dict[str, Any]:
    slow = _SlowCallbacks()
    if args.debug_asyncio:
        loop = asyncio.get_running_loop()
        loop.set_debug(True)
        loop.slow_callback_duration = args.slow_ms / 1000
        logging.getLogger("asyncio").addHandler(slow)
    result = await profile_run(args)
    result["slow_callbacks"] = slow.seen[:30]
    return result


def cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--seed", type=int, default=5)
    parser.add_argument("--explain", type=int, default=8, help="SELECT shapes to EXPLAIN")
    parser.add_argument("--write", help="append a Markdown summary to this file")
    parser.add_argument("--json", help="write the full JSON result here instead of stdout")
    parser.add_argument("--keep", action="store_true", help="keep the run and its rows")
    parser.add_argument("--debug-asyncio", action="store_true", help="name slow callbacks")
    parser.add_argument("--gc-freeze", action="store_true", help="gc.freeze() after startup")
    parser.add_argument("--slow-ms", type=float, default=50, help="debug-mode threshold")
    args = parser.parse_args()
    result = asyncio.run(main(args))
    output = json.dumps(result, indent=2, default=str)
    if args.json:
        Path(args.json).write_text(output + "\n")
        print(f"wrote {args.json}")
    else:
        print(output)
    if args.write:
        path = Path(args.write)
        existing = path.read_text() if path.exists() else ""
        path.write_text(existing + ("\n" if existing else "") + markdown(result))
        print(f"appended to {path}")


if __name__ == "__main__":
    cli()
