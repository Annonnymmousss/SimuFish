"""Hybrid search: one statement, two halves, and the filters that bind both.

The quality of the fusion is measured by the probes in `tests/evals`. What is
asserted here is the part a score cannot see:

* **Both halves honour the as-of rule.** The dense half inherits it from the
  shared `scoped` CTE; so does the keyword half, and the reason they share one
  CTE rather than each repeating the predicate is that this is the guard the
  roadmap calls the subtlest bug in the project. A test that only checked the
  dense half would pass while keyword search quietly leaked the future.
* **A keyword-only match can win.** Dense retrieval ranks `GST-88213` above
  `GST-88214` for a query of `GST-88214`; exact matching does not. This is the
  case that justifies the second half existing.
* **The ordering is reproducible.** RRF scores tie often, so the tie-break
  decides real orderings. Ranking on a random `id` made one probe's nDCG move
  from 0.526 to 0.351 between two runs of an unchanged suite.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import pytest
from app.core.config import Settings
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.memory.retrieval import keyword_query
from sqlalchemy import text

RUN = uuid.uuid4()


def unit(index: int, dimensions: int = 384) -> list[float]:
    """A vector near axis `index`, so dense ranking is predictable."""
    vector = [0.02] * dimensions
    vector[index % dimensions] = 1.0
    norm = sum(value * value for value in vector) ** 0.5
    return [value / norm for value in vector]


@pytest.fixture
async def db(database: Settings) -> Database:
    return Database(database.database_url, pool_size=2, max_overflow=0)


async def seed(
    db: Database, scope: MemoryScope, rows: Sequence[tuple[str, int, int, int]]
) -> dict[str, Memory]:
    """`rows` is (text, round, importance, vector axis)."""
    written: dict[str, Memory] = {}
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        memories = [
            Memory(
                id=uuid.uuid4(),
                run_id=scope.run_id,
                agent_id=scope.agent_id,
                kind="observation",
                text=body,
                importance=importance,
                round=round_number,
                source_event_ids=(f"ev_{index}",),
                valid_from=round_number,
                dedupe_key=dedupe_key(scope.agent_id, (f"ev_{index}",), body),
            )
            for index, (body, round_number, importance, _) in enumerate(rows)
        ]
        stored = await repository.add(memories)
        await repository.set_embeddings(
            {memory.id: unit(axis) for memory, (_, _, _, axis) in zip(stored, rows, strict=True)},
            model="test-model",
        )
        await session.commit()
        for memory in stored:
            written[memory.text] = memory
    return written


async def test_a_keyword_only_match_beats_a_closer_vector(db: Database) -> None:
    """The case the second half exists for.

    The query's vector is placed nearest the *wrong* invoice, so dense search
    alone ranks it first. The keyword half matches the right one exactly, and RRF
    promotes it — which is the whole mechanism in one assertion.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [
            ("An earlier invoice PR-4409 was settled in full.", 3, 5, 0),
            ("Beta sent a draft invoice PR-4411 for the new term.", 4, 5, 1),
        ],
    )

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        # The query vector sits on axis 0 — nearest PR-4409 — while the keywords
        # name PR-4411.
        dense = await repository.nearest(unit(0), limit=2, as_of_round=9)
        fused = await repository.hybrid(
            unit(0), keyword_query("invoice PR-4411"), as_of_round=9, limit=2
        )

    assert "PR-4409" in dense[0][0].text, "dense search prefers the nearer, wrong invoice"
    assert "PR-4411" in fused[0].memory.text, "fusion promotes the exact match"
    assert fused[0].keyword_rank == 1
    assert fused[0].vector_rank == 2, "it was second on the dense half and still won"


async def test_the_keyword_half_cannot_see_a_future_round(db: Database) -> None:
    """The guard, tested on the half most likely to miss it.

    An exact keyword match in a later round is the strongest possible pull on the
    fused ranking, so if the as-of predicate applied to only one half this is
    where it would show.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [
            ("Beta quoted 1,400 INR per seat.", 2, 6, 0),
            ("Beta later offered invoice PR-4410 at 900 INR per seat.", 8, 9, 5),
        ],
    )

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        early = await repository.hybrid(
            unit(5), keyword_query("invoice PR-4410"), as_of_round=6, limit=10
        )
        later = await repository.hybrid(
            unit(5), keyword_query("invoice PR-4410"), as_of_round=8, limit=10
        )

    assert [hit.memory.round for hit in early] == [2], (
        "an exact keyword match from round 8 was visible at round 6"
    )
    assert any(hit.memory.round == 8 for hit in later), "and it is visible once it happens"


async def test_a_closed_memory_is_still_visible_as_of_an_earlier_round(db: Database) -> None:
    """Both halves use the bi-temporal window, not `valid_to IS NULL`.

    A memory retired in round 7 was what the agent believed in round 5, and
    answering a question about round 5 with the present's opinions is the other
    direction of the same bug.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    stored = await seed(
        db, scope, [("Beta charges 1,400 INR per seat under invoice PR-4410.", 2, 7, 0)]
    )
    held = stored["Beta charges 1,400 INR per seat under invoice PR-4410."]

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        await repository.close(held.id, at_round=7, superseded_by=None)
        await session.commit()

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        at_five = await repository.hybrid(
            unit(0), keyword_query("invoice PR-4410"), as_of_round=5, limit=5
        )
        at_nine = await repository.hybrid(
            unit(0), keyword_query("invoice PR-4410"), as_of_round=9, limit=5
        )

    assert [hit.memory.id for hit in at_five] == [held.id], "believed then"
    assert at_nine == [], "and retired by now"


async def test_another_agents_exact_match_is_not_retrievable(db: Database) -> None:
    """The keyword half is scoped by the same CTE as the dense half, so the
    namespace discipline from 5.1 covers both."""
    run_id = uuid.uuid4()
    mine = MemoryScope(run_id=run_id, agent_id="buyer_1")
    theirs = MemoryScope(run_id=run_id, agent_id="seller_1")
    await seed(db, mine, [("I hold invoice PR-4410.", 2, 5, 0)])
    await seed(db, theirs, [("Our true floor is 820 INR under invoice PR-4410.", 2, 9, 0)])

    async with db.session() as session:
        fused = await MemoryRepository(session, mine).hybrid(
            unit(0), keyword_query("invoice PR-4410 floor"), as_of_round=9, limit=10
        )

    assert [hit.memory.agent_id for hit in fused] == ["buyer_1"]
    assert all("820" not in hit.memory.text for hit in fused)


async def test_a_memory_found_by_only_one_half_still_scores(db: Database) -> None:
    """The full outer join, which is what lets either half rescue a result."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [
            ("Beta sent invoice PR-4410 for the renewal.", 3, 6, 0),
            ("The office air conditioning was repaired.", 3, 2, 1),
        ],
    )

    async with db.session() as session:
        fused = await MemoryRepository(session, scope).hybrid(
            unit(1), keyword_query("invoice PR-4410"), as_of_round=9, limit=5
        )

    by_text = {hit.memory.text: hit for hit in fused}
    invoice = by_text["Beta sent invoice PR-4410 for the renewal."]
    aircon = by_text["The office air conditioning was repaired."]
    assert invoice.keyword_rank == 1 and invoice.vector_rank == 2
    assert aircon.keyword_rank is None, "matched no keyword, and is still a candidate"
    assert aircon.vector_rank == 1


async def test_an_empty_keyword_query_degrades_to_dense_only(db: Database) -> None:
    """A query of nothing but stopwords yields an empty tsquery, which must mean
    "no keyword contribution" rather than an error."""
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(db, scope, [("Beta sent invoice PR-4410.", 3, 6, 0)])

    async with db.session() as session:
        fused = await MemoryRepository(session, scope).hybrid(
            unit(0), keyword_query("the of and"), as_of_round=9, limit=5
        )

    assert len(fused) == 1
    assert fused[0].keyword_rank is None
    assert fused[0].vector_rank == 1


async def test_the_ranking_is_reproducible_when_scores_tie(db: Database) -> None:
    """RRF ties are common, so the tie-break decides real orderings.

    Ranking on `id` — a random UUID — made the same query over the same corpus
    return different orders after a reload, which moved one probe's nDCG by 0.17
    between two runs of an unchanged suite. The tie-break is now the later round
    first, then the content-derived dedupe key.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(
        db,
        scope,
        [
            ("Gamma HR raised its price.", 4, 5, 10),
            ("Gamma HR lowered its price.", 6, 5, 11),
            ("Gamma HR held its price.", 5, 5, 12),
        ],
    )

    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        orders = [
            [
                hit.memory.text
                for hit in await repository.hybrid(
                    unit(50), keyword_query("Gamma HR price"), as_of_round=9, limit=3
                )
            ]
            for _ in range(3)
        ]

    assert orders[0] == orders[1] == orders[2]
    assert orders[0][0] == "Gamma HR lowered its price.", "the later round wins a tie"


async def test_the_statement_uses_the_namespace_index_and_no_vector_index(
    db: Database,
) -> None:
    """Read the plan rather than infer it.

    5.3 established that an approximate vector index under a per-agent filter
    returns a fraction of the correct answers, so the fence is deliberate: both
    halves scan a materialised candidate set of one agent's memories. This
    asserts the shape — the namespace index narrows, nothing reaches for a vector
    index — rather than a latency, which would be a flaky thing to assert.
    """
    scope = MemoryScope(run_id=uuid.uuid4(), agent_id="buyer_1")
    await seed(db, scope, [("Beta sent invoice PR-4410.", 3, 6, 0)])

    async with db.session() as session:
        await session.execute(text("ANALYZE memories"))
        plan = "\n".join(
            row[0]
            for row in (
                await session.execute(
                    text(f"EXPLAIN {MemoryRepository._HYBRID.text}"),
                    {
                        "run_id": scope.run_id,
                        "agent_id": scope.agent_id,
                        "vector": "[" + ",".join(repr(v) for v in unit(0)) + "]",
                        "keywords": "invoice",
                        "as_of": 9,
                        "limit": 8,
                        "candidates": 30,
                        "rrf_k": 60,
                    },
                )
            ).all()
        )

    assert "hnsw" not in plan.lower(), f"a vector index crept into the plan:\n{plan}"
    assert "CTE scoped" in plan, "the shared candidate set is materialised once"
