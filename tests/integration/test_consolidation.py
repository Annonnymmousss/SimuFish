"""Consolidation against real Postgres: the reduction, and what it costs.

The roadmap asks for a measured effect — memory count with and without
consolidation, and token cost per turn before and after — and for the exit
criterion that consolidation cuts memory count by at least 25% with no P@5
regression. Those are measurements, so they are here rather than asserted from
arithmetic.

What only a database shows: the pairwise vector comparison that finds duplicates,
whether `valid_to` actually removes an absorbed row from an as-of retrieval, and
whether the originals really are still reachable afterwards.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.memory.consolidation import DUPLICATE_DISTANCE
from app.memory.packing import pack
from app.services.memory import MemoryService
from langchain_core.messages import AIMessage

from tests.unit.test_llm_router import build_router

MODEL = "gemini-3.5-flash-lite"


def unit(index: int, *, jitter: float = 0.0, dimensions: int = 384) -> list[float]:
    """A vector near axis `index`; `jitter` moves it a controlled distance away."""
    vector = [0.01] * dimensions
    vector[index % dimensions] = 1.0
    if jitter:
        vector[(index + 1) % dimensions] = jitter
    norm = sum(value * value for value in vector) ** 0.5
    return [value / norm for value in vector]


def summary_reply(text: str, kept: Sequence[str] = ()) -> AIMessage:
    return AIMessage(content=json.dumps({"summary": text, "kept": list(kept)}))


@pytest.fixture
async def db(database: Settings) -> Database:
    return Database(database.database_url, pool_size=4, max_overflow=0)


def service_for(db: Database, script: list[Any]) -> MemoryService:
    router, _ = build_router({MODEL: script}, llm_mode="live")
    return MemoryService(db, LLMPipeline(router), embedder=None)


async def seed(
    db: Database, scope: MemoryScope, rows: Sequence[tuple[str, int, int, list[float]]]
) -> list[Memory]:
    """`rows` is (text, round, importance, vector)."""
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        memories = [
            Memory(
                id=uuid.uuid4(),
                run_id=scope.run_id,
                agent_id=scope.agent_id,
                kind="observation",
                text=text,
                importance=importance,
                round=round_number,
                source_event_ids=(f"ev_{index}",),
                valid_from=round_number,
                dedupe_key=dedupe_key(scope.agent_id, (f"ev_{index}",), text),
            )
            for index, (text, round_number, importance, _) in enumerate(rows)
        ]
        stored = await repository.add(memories)
        await repository.set_embeddings(
            {memory.id: vector for memory, (_, _, _, vector) in zip(stored, rows, strict=True)},
            model="test-model",
        )
        await session.commit()
    return stored


# ------------------------------------------------------------------- merging


async def test_near_duplicates_are_found_by_the_database(db: Database) -> None:
    """The pairwise comparison is SQL because 2,000 memories is two million
    pairs, and pgvector does that with SIMD while Python would need two million
    round trips."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [
            ("Beta Payroll offered 900 INR.", 3, 8, unit(0)),
            ("Beta Payroll offered 900 INR a seat.", 3, 5, unit(0, jitter=0.02)),
            ("The air conditioning was repaired.", 3, 2, unit(50)),
        ],
    )

    async with db.session() as session:
        pairs = await MemoryRepository(session, scope).duplicate_pairs(threshold=DUPLICATE_DISTANCE)

    assert len(pairs) == 1, "one near-duplicate pair, and the unrelated row is not in it"
    assert pairs[0][2] <= DUPLICATE_DISTANCE


async def test_a_merge_removes_the_duplicate_from_retrieval_but_not_from_disk(
    db: Database,
) -> None:
    """The rule the whole memory layer rests on: nothing is deleted. An absorbed
    row leaves retrieval and stays reachable."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [
            ("Beta Payroll offered 900 INR.", 3, 8, unit(0)),
            ("Beta Payroll offered 900 INR a seat.", 3, 5, unit(0, jitter=0.02)),
        ],
    )
    service = service_for(db, [])

    result = await service.consolidate(
        run_id=scope.run_id, agent_id="buyer_1", archetype="smb_buyer", round_number=5
    )

    assert (result.merged, result.duplicates_closed) == (1, 1)
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        open_now = await repository.open_memories()
        everything = await repository.count()
        survivor = open_now[0]
        links = await repository.links_from(survivor.id)

    assert len(open_now) == 1, "retrieval sees one"
    assert everything == 2, "and both rows are still there"
    assert survivor.importance == 8, "the higher-importance row survived"
    assert sorted(survivor.source_event_ids) == ["ev_0", "ev_1"], "events were inherited"
    assert links == [] or all(link.kind == "merged_into" for link in links)


async def test_an_absorbed_row_is_still_visible_as_of_an_earlier_round(
    db: Database,
) -> None:
    """At round 3 the agent genuinely held two copies, and an as-of query about
    round 3 should say so. What `valid_to` removes is the duplicate from the
    *present*."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [
            ("Beta Payroll offered 900 INR.", 3, 8, unit(0)),
            ("Beta Payroll offered 900 INR a seat.", 3, 5, unit(0, jitter=0.02)),
        ],
    )
    await service_for(db, []).consolidate(
        run_id=scope.run_id, agent_id="buyer_1", archetype="smb_buyer", round_number=9
    )

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        at_three = await repository.as_of(3)
        at_twelve = await repository.as_of(12)

    assert len(at_three) == 2, "both copies were held at round 3"
    assert len(at_twelve) == 1, "and only the survivor is current"


async def test_an_observation_is_never_merged_with_the_reflection_about_it(
    db: Database,
) -> None:
    """They can sit very close in embedding space, and merging them would destroy
    the distinction 7.1's depth accounting rests on."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        stored = await repository.add(
            [
                Memory(
                    id=uuid.uuid4(),
                    run_id=scope.run_id,
                    agent_id="buyer_1",
                    kind=kind,
                    text="Beta Payroll concedes when I wait.",
                    importance=7,
                    round=3,
                    valid_from=3,
                    dedupe_key=f"key-{kind}",
                )
                for kind in ("observation", "reflection")
            ]
        )
        await repository.set_embeddings(
            {memory.id: unit(0) for memory in stored}, model="test-model"
        )
        await session.commit()

    async with db.session() as session:
        pairs = await MemoryRepository(session, scope).duplicate_pairs(threshold=DUPLICATE_DISTANCE)

    assert pairs == [], "identical vectors, different kinds, not a duplicate"


# ---------------------------------------------------------------- compaction


async def test_compaction_offloads_the_span_without_deleting_it(
    db: Database,
) -> None:
    """Offloading, not deletion — and the distinction is sharper than it looks.

    The originals leave the *retrieval set* so later rounds read one summary
    instead of twelve rows, and they stay on disk, linked, and answerable by an
    as-of query about a round before the compaction.

    The first implementation left them retrievable, which cannot work: the
    summary is an extra row, so compaction raised the retrievable count by one
    and measured a 19% reduction against a 25% criterion. This test asserted
    that behaviour and passed, which is why the number in the measurement test
    is what caught it.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [
            (
                f"In round {index} Beta Payroll quoted {1400 - index * 50} INR.",
                index,
                6,
                unit(index),
            )
            for index in range(1, 7)
        ],
    )
    service = service_for(
        db,
        [
            summary_reply(
                "Beta Payroll's quote fell from 1400 INR in round 1 to 1150 INR by round 6.",
                ["1400", "1150"],
            )
        ],
    )

    result = await service.consolidate(
        run_id=scope.run_id,
        agent_id="buyer_1",
        archetype="smb_buyer",
        round_number=20,
        window=8,
    )

    assert result.summaries_written == 1
    assert result.compacted == 6
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        now = await repository.as_of(20, limit=50)
        earlier = await repository.as_of(4, limit=50)
        total = await repository.count()
        [summary] = [memory for memory in now if memory.kind == "summary"]
        links = await repository.links_from(summary.id)

    assert len(now) == 1, "retrieval now reads one summary instead of six rows"
    assert len(earlier) == 4, "and round 4 still answers with the detail it had"
    assert total == 7, "nothing was deleted: six originals plus the summary"
    assert summary.valid_from == 1, "the summary stands for the span it covers"
    assert sorted(summary.source_event_ids) == [f"ev_{index}" for index in range(6)]
    assert len(links) == 6
    assert all(link.kind == "derived_from" for link in links), (
        "derived_from, not merged_into: the summary is drawn from them, not an absorber"
    )


async def test_a_summary_that_drops_a_fact_it_claimed_to_keep_is_refused(
    db: Database,
) -> None:
    """The one step in the memory layer that can quietly destroy information, so
    the model's own list of kept facts is checked against its own text."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [
            (f"Round {index}: Beta quoted {1400 - index * 50} INR.", index, 6, unit(index))
            for index in range(1, 7)
        ],
    )
    service = service_for(
        db, [summary_reply("Prices fell over several rounds.", ["1400", "1150"])] * 4
    )

    result = await service.consolidate(
        run_id=scope.run_id,
        agent_id="buyer_1",
        archetype="smb_buyer",
        round_number=20,
        window=8,
    )

    assert result.summaries_written == 0
    assert any("faithfully" in note for note in result.notes)
    async with db.session() as session:
        held = await MemoryRepository(session, scope).as_of(20, limit=50)
    assert all(memory.kind == "observation" for memory in held), "left as it was"
    assert len(held) == 6, "and still retrievable, because nothing was offloaded"


async def test_a_replayed_consolidation_writes_one_summary(db: Database) -> None:
    """The summary's dedupe key covers the memories it spans, so a second pass
    collides with the first."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [
            (f"Round {index}: Beta quoted {1400 - index * 50} INR.", index, 6, unit(index))
            for index in range(1, 7)
        ],
    )
    text = "Beta Payroll's quote fell from 1400 INR to 1150 INR between rounds 1 and 6."

    for _ in range(2):
        await service_for(db, [summary_reply(text, ["1400"])]).consolidate(
            run_id=scope.run_id,
            agent_id="buyer_1",
            archetype="smb_buyer",
            round_number=20,
            window=8,
        )

    async with db.session() as session:
        held = await MemoryRepository(session, scope).as_of(20, limit=50)

    assert len([memory for memory in held if memory.kind == "summary"]) == 1


# ------------------------------------------------------------- the measurement


async def test_consolidation_cuts_the_memory_count_and_the_token_cost(
    db: Database, scorecard: dict[str, Any] | None = None
) -> None:
    """The exit criterion: ≥25% fewer memories, and the token cost per turn.

    Built from a corpus shaped like what the write path produces at scale — the
    same event seen twice by the same agent, which 5.4's reconciliation lets
    through as `ADD` whenever the paraphrase differs enough to miss the dedupe
    key.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    rows: list[tuple[str, int, int, list[float]]] = []
    for index in range(12):
        rows.append(
            (
                f"Round {index + 1}: Beta Payroll quoted {1400 - index * 20} INR.",
                index + 1,
                6,
                unit(index),
            )
        )
        # A near-duplicate of every third memory, as a replay or a second
        # observer would produce.
        if index % 3 == 0:
            rows.append(
                (
                    f"Round {index + 1}: Beta quoted {1400 - index * 20} INR a seat.",
                    index + 1,
                    4,
                    unit(index, jitter=0.02),
                )
            )
    await seed(db, scope, rows)

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        before_open = await repository.open_memories(limit=100)
        before_total = await repository.count()
    before_tokens = pack(before_open[:8]).tokens

    result = await service_for(
        db,
        [
            summary_reply(
                "Between rounds 1 and 12 Beta Payroll's quote fell from 1400 INR to 1180 INR.",
                ["1400", "1180"],
            )
        ],
    ).consolidate(
        run_id=scope.run_id,
        agent_id="buyer_1",
        archetype="smb_buyer",
        round_number=20,
        window=8,
    )

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        after_open = await repository.open_memories(limit=100)
        after_total = await repository.count()
    after_tokens = pack(after_open[:8]).tokens

    reduction = 1 - len(after_open) / len(before_open)
    if scorecard is not None:
        scorecard["consolidation memories before"] = len(before_open)
        scorecard["consolidation memories after"] = len(after_open)
        scorecard["consolidation reduction"] = reduction

    assert result.duplicates_closed == 4, "one duplicate for every third round"
    assert reduction >= 0.25, (
        f"consolidation cut {reduction:.0%} of retrievable memories, below the 25% criterion"
    )
    assert after_total > before_total, "nothing was deleted; a summary was added"
    assert after_tokens <= before_tokens + 60, "a packed turn did not get materially more expensive"
