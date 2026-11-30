"""Controlled decisions over actual scoped hybrid/composite retrieval and referee state.

No model decides the action. The fixed rule buys once when the top retrieved
memory recommends it and current price is at most 12. Weights enter only recall.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from math import sqrt
from typing import Any
from uuid import uuid5

from app.agents.graph.checkpointer import checkpointer
from app.agents.middleware import LLMPipeline
from app.agents.personas import Mechanisms, RouterPolicy
from app.core.config import Settings
from app.domain.actions import Wait
from app.domain.deliberation import AgentDeliberation, DeliberationBatch
from app.domain.memory import Memory, MemoryScope
from app.domain.referee import RefereeConfig, RefereeState, RoundRequest, Submission
from app.domain.scheduling import Schedule
from app.domain.sensitivity import SweepPlan
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.infra.repositories.memories import MemoryRepository
from app.memory.retrieval import RetrievalRequest
from app.services.personas import ScopedPersonaMemory
from app.services.runs import RunService
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

SIGNALS = (
    ("AVOID: Product may be unsuitable.", 1, "press", 1.0),
    ("BUY: Product suits the planned purchase.", 9, "seller", 0.9),
    ("Background: Product has an ordinary label.", 1, "press", 0.1),
)


class ControlEmbedder:
    model = "sensitivity-control-384-v1"

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        scores = {text: cosine for text, _, _, cosine in SIGNALS}
        return [
            [scores.get(text, 1.0), sqrt(1 - scores.get(text, 1.0) ** 2), *([0.0] * 382)]
            for text in texts
        ]


def plans() -> tuple[SweepPlan, SweepPlan]:
    from tests.unit.test_referee import config

    run = config()
    # Fixed profiles across both sweeps. A trusted, important BUY signal competes
    # with a more query-relevant, low-importance AVOID signal.
    profiles = tuple(
        p.model_copy(
            update={
                "traits": {**p.traits, "herd_bias": 1.0},
                "trust": {"seller": 1.0, "press": 0.0},
            }
        )
        if p.agent_id in {"buyer_a", "buyer_b"}
        else p
        for p in run.world.agent_profiles
    )
    run = run.model_copy(
        update={"world": run.world.model_copy(update={"agent_profiles": profiles})}
    )
    metrics = ("balance:seller:budget", "holding:buyer_a:Product", "holding:buyer_b:Product")
    return (
        SweepPlan(
            name="Initial Product price",
            run=run,
            lever="price",
            values=(Decimal(5), Decimal(10), Decimal(15), Decimal(20)),
            metrics=metrics,
        ),
        SweepPlan(
            name="Relevance weight factor",
            run=run,
            lever="retrieval",
            values=(Decimal("0.8"), Decimal("1.0"), Decimal("1.1"), Decimal("1.2")),
            metrics=metrics,
        ),
    )


class RetrievalTurns:
    def __init__(self, db: Database, pipeline: LLMPipeline) -> None:
        self.db, self.pipeline, self.embedder = db, pipeline, ControlEmbedder()

    async def deliberate(
        self, run: RefereeConfig, state: RefereeState, schedule: Schedule, **kwargs: Any
    ) -> DeliberationBatch:
        turns = []
        for selection in schedule.selections:
            actor = selection.agent_id
            proposal = Wait(reason="Controlled non-buyer or already purchased")
            evidence = ()
            if actor in {"buyer_a", "buyer_b"} and not state.holdings.get(actor, {}).get(
                "Product", 0
            ):
                scope = MemoryScope(run_id=run.run_id, agent_id=actor)
                async with self.db.session() as session:
                    repo = MemoryRepository(session, scope)
                    memories = [
                        Memory(
                            id=uuid5(run.run_id, f"sweep:{actor}:{index}"),
                            run_id=run.run_id,
                            agent_id=actor,
                            kind="observation",
                            text=text,
                            importance=importance,
                            round=0,
                            valid_from=0,
                            provenance={"actor_id": source},
                            dedupe_key=f"sweep-control-{index}",
                        )
                        for index, (text, importance, source, _) in enumerate(SIGNALS)
                    ]
                    await repo.add(memories)
                    vectors = await self.embedder.embed([m.text for m in memories])
                    await repo.set_embeddings(
                        dict(zip([m.id for m in memories], vectors, strict=True)),
                        model=self.embedder.model,
                    )
                    await session.commit()
                person = next(p for p in run.world.agent_profiles if p.agent_id == actor)
                mechanism = Mechanisms.from_profile(
                    person, RouterPolicy(controls=kwargs["persona_controls"])
                )
                recalled = await ScopedPersonaMemory(
                    self.db, self.pipeline, self.embedder, scope
                ).recall(
                    RetrievalRequest(
                        query="Product purchase",
                        keywords="",
                        as_of_round=state.round_number,
                        limit=1,
                    ),
                    weights=mechanism.weights,
                    trust=person.trust,
                )
                if not recalled:
                    raise RuntimeError("Controlled memory pool unexpectedly empty")
                top = recalled[0]
                evidence = (str(top.memory.id),)
                reason = f"Top memory: {top.memory.text}; score={top.score:.6f}"
                if top.memory.text.startswith("BUY:") and state.prices["Product"] <= 12:
                    from tests.unit.test_referee import buy

                    proposal = buy().model_copy(update={"reason": reason})
                else:
                    proposal = Wait(reason=reason)
            turns.append(
                AgentDeliberation(
                    agent_id=actor,
                    round_number=schedule.round_number,
                    proposal=proposal,
                    source="model",
                    evidence_ids=evidence,
                )
            )
        return DeliberationBatch(
            request=RoundRequest(
                run_id=run.run_id,
                round_number=schedule.round_number,
                actions=tuple(Submission(agent_id=t.agent_id, action=t.proposal) for t in turns),
            ),
            turns=tuple(turns),
        )


@asynccontextmanager
async def service(
    settings: Settings | None = None,
) -> AsyncIterator[tuple[RunService, AsyncPostgresSaver]]:
    from tests.integration.test_broadcast import pipeline_for
    from tests.integration.test_run_controls import manager

    settings = settings or Settings()
    db = Database(settings.database_url)
    pipeline, models = pipeline_for(db)
    registry = pipeline.router._pool.registry
    registry._specs = {
        name: replace(spec, rpm=100_000, tpm=1_000_000_000, rpd=100_000)
        for name, spec in registry._specs.items()
    }
    bus = RunEventBus()
    try:
        async with checkpointer(settings) as saver:
            yield manager((db, pipeline, models, bus, saver), RetrievalTurns(db, pipeline)), saver
    finally:
        bus.close()
        await db.dispose()
