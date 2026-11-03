"""The probe harness: load the golden run, run a retriever over it, score it.

Shared by 6.1's baseline and every later experiment, so that "hybrid beats
cosine" is a comparison of two retrievers over one corpus and one set of labels
rather than two measurements that happen to be adjacent.

**Real embeddings, not synthetic ones.** The load harness in 5.5 substituted
fitted vectors because it was measuring storage; this is measuring retrieval
*quality*, so the vectors have to be the ones production would produce.
`bge-small-en-v1.5` is deterministic, so the corpus embeds identically on every
run, and the embedding cache means it is computed once per machine.

**Postgres, not an in-memory store.** The baseline would give the same answers
either way — 5.3 established that per-agent retrieval is an exact scan — but 6.2's
hybrid search is one SQL statement, and a harness that could not run it would
have to be replaced exactly when it started to matter.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.memory.query import QueryInputs, QueryStrategy
from app.memory.retrieval import RetrievalRequest, Retriever
from sqlalchemy import text

from tests.evals.retrieval_metrics import ProbeScore, Summary, score_probe, summarise

CASES = Path(__file__).parent / "cases"


@dataclass(frozen=True)
class Probe:
    """One labelled question, and when it is asked."""

    id: str
    split: str
    agent: str
    round: int
    query: str
    relevant: dict[str, int]
    forbidden: tuple[str, ...]


@dataclass(frozen=True)
class World:
    """The run's standing context: what a query can be built out of."""

    entities: tuple[str, ...]
    goals: dict[str, tuple[str, ...]]
    feed: dict[int, str]

    def inputs_for(self, probe: Probe) -> QueryInputs:
        return QueryInputs(
            question=probe.query,
            situation=self.feed.get(probe.round, ""),
            goals=self.goals.get(probe.agent, ()),
            entities=self.entities,
        )


def load_world() -> World:
    raw = yaml.safe_load((CASES / "golden_run.yaml").read_text())["run"]
    return World(
        entities=tuple(raw.get("entities") or ()),
        goals={agent: tuple(goals) for agent, goals in (raw.get("goals") or {}).items()},
        feed={
            int(round_number): " ".join(text.split())
            for round_number, text in (raw.get("feed") or {}).items()
        },
    )


@dataclass(frozen=True)
class GoldenRun:
    """The frozen corpus, once it is in the database.

    `labels` maps the fixture's readable ids (`m07`) to the UUIDs the rows were
    written with, so the probes can be labelled by hand in YAML and scored
    against whatever the database returns.
    """

    run_id: uuid.UUID
    agents: dict[str, str]
    labels: dict[uuid.UUID, str]
    memories: int


def load_probes(split: str | None = None) -> list[Probe]:
    raw = yaml.safe_load((CASES / "retrieval_probes.yaml").read_text())
    probes = [
        Probe(
            id=entry["id"],
            split=entry["split"],
            agent=entry["agent"],
            round=entry["round"],
            query=entry["query"],
            relevant=dict(entry.get("relevant") or {}),
            forbidden=tuple(entry.get("forbidden") or []),
        )
        for entry in raw["probes"]
    ]
    return [probe for probe in probes if split is None or probe.split == split]


async def load_golden_run(db: Database, embedder: Any) -> GoldenRun:
    """Write the fixture into a fresh run and embed it for real.

    A new `run_id` each time rather than a fixed one: the corpus is frozen, the
    run it lives in is not, and a hard-coded id would make two concurrent
    harnesses fight over the same rows.
    """
    raw = yaml.safe_load((CASES / "golden_run.yaml").read_text())
    run_id = uuid.uuid4()
    labels: dict[uuid.UUID, str] = {}
    by_agent: dict[str, list[Memory]] = {}

    for entry in raw["memories"]:
        identifier = uuid.uuid4()
        labels[identifier] = entry["id"]
        by_agent.setdefault(entry["agent"], []).append(
            Memory(
                id=identifier,
                run_id=run_id,
                agent_id=entry["agent"],
                kind="observation",
                text=entry["text"],
                importance=entry["importance"],
                round=entry["round"],
                source_event_ids=(f"ev_{entry['id']}",),
                # `actor_id` is the key the write path uses (5.4), so the
                # fixture reaches the social term by the same route a real
                # memory does rather than through a special case.
                provenance={
                    "fixture": entry["id"],
                    **({"actor_id": entry["actor"]} if entry.get("actor") else {}),
                },
                valid_from=entry["round"],
                embedding_model=embedder.model,
                dedupe_key=dedupe_key(entry["agent"], (f"ev_{entry['id']}",), entry["text"]),
            )
        )

    async with db.session() as session:
        for agent_id, memories in by_agent.items():
            repository = MemoryRepository(session, MemoryScope(run_id=run_id, agent_id=agent_id))
            written = await repository.add(memories)
            vectors = await embedder.embed([memory.text for memory in written])
            await repository.set_embeddings(
                {memory.id: vector for memory, vector in zip(written, vectors, strict=True)},
                model=embedder.model,
            )
        await session.commit()
        # The planner has statistics from an empty table otherwise, and 5.3
        # showed it choosing differently once it knows the row count.
        await session.execute(text("ANALYZE memories"))
        await session.commit()

    return GoldenRun(
        run_id=run_id,
        agents=dict(raw["run"]["agents"]),
        labels=labels,
        memories=len(labels),
    )


async def drop_golden_run(db: Database, golden: GoldenRun) -> None:
    async with db.session() as session:
        await session.execute(
            text("DELETE FROM memories WHERE run_id = :run_id"), {"run_id": golden.run_id}
        )
        await session.commit()


async def run_probes(
    retriever_for: Any,
    golden: GoldenRun,
    probes: Sequence[Probe],
    *,
    strategy: QueryStrategy | None = None,
    candidates: int | None = None,
) -> tuple[list[ProbeScore], Summary]:
    """Score a retriever over every probe.

    `retriever_for` is a callable taking a `MemoryScope` and returning a
    `Retriever`, because a retriever is bound to one agent's namespace exactly as
    a repository is — the alternative would be an agent id threaded through
    `retrieve()`, which is the design 5.1 rejected.

    `strategy` builds the query from the probe's question, the round's feed and
    the agent's goals. Without one the probe's question is sent as-is, which is
    how every row before 6.5 was measured — so adding query construction does not
    silently restate the earlier numbers.
    """
    world = load_world() if strategy is not None else None
    scores = []
    for probe in probes:
        scope = MemoryScope(run_id=golden.run_id, agent_id=probe.agent)
        retriever: Retriever = retriever_for(scope)
        if strategy is not None and world is not None:
            built = await strategy.build(world.inputs_for(probe))
            request = RetrievalRequest(
                query=built.dense,
                as_of_round=probe.round,
                keywords=built.keywords,
                extra_queries=built.extra,
                question=built.question or probe.query,
            )
        else:
            request = RetrievalRequest(query=probe.query, as_of_round=probe.round)
        if candidates is not None:
            request = replace(request, candidates=candidates)
        results = await retriever.retrieve(request)
        ranked = [golden.labels[result.memory.id] for result in results]
        scores.append(score_probe(probe.id, ranked, probe.relevant, forbidden=probe.forbidden))
    return scores, summarise(scores)
