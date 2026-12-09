"""Memory persistence, scoped to one agent in one run by construction.

**The scope is a constructor argument, not a parameter.** Every method here
filters by the `MemoryScope` the repository was built with, and there is no method
that accepts a run or agent id. That is the whole design: cross-agent leakage is
the failure that invalidates every result a simulation produces — an agent acting
on what a competitor privately knew looks exactly like an agent acting on good
inference — and it is invisible when it happens. A convention ("remember to filter
by agent") is one forgotten `where` away from silently wrong output, so the filter
is applied in one place that every read goes through.

What that costs: a caller wanting two agents' memories builds two repositories.
That is the intended friction. Anything that genuinely needs to cross the boundary
— the decision inspector, the analyst reading a whole run — gets its own
deliberately-named reader rather than an optional argument here.

Writes do not commit. The service owns the transaction, so a round's memories and
the links between them land together or not at all.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import CursorResult, Select, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.events import Event
from app.domain.memory import (
    Belief,
    CoreMemory,
    FusedHit,
    LinkKind,
    Memory,
    MemoryLink,
    MemoryScope,
)
from app.infra.models import (
    EMBEDDING_DIMENSIONS,
    AgentCoreMemoryRow,
    BeliefEventRow,
    BeliefRow,
    MemoryLinkRow,
    MemoryRow,
)
from app.infra.repositories.base import SQLAlchemyRepository

#: Rows per INSERT statement.
#:
#: Postgres accepts at most 32,767 bind parameters in a single statement, and a
#: memory binds 17 of them — so one multi-row INSERT tops out at 1,927 memories
#: and fails above that with a driver-level error that names neither the limit
#: nor the caller. A thousand leaves room for a column to be added later without
#: quietly re-introducing the ceiling.
#:
#: Found by a test that needed 2,500 rows to put Postgres over the threshold
#: where it prefers an index, not by a round, which writes tens.
_INSERT_CHUNK = 1_000


def _to_memory(row: MemoryRow) -> Memory:
    return Memory(
        id=row.id,
        run_id=row.run_id,
        agent_id=row.agent_id,
        kind=row.kind,
        text=row.text,
        importance=row.importance,
        round=row.round,
        source_event_ids=tuple(row.source_event_ids),
        provenance=dict(row.provenance),
        valid_from=row.valid_from,
        valid_to=row.valid_to,
        ingested_at=row.ingested_at,
        superseded_by=row.superseded_by,
        access_count=row.access_count,
        last_accessed_round=row.last_accessed_round,
        decay=row.decay,
        embedding_model=row.embedding_model,
        dedupe_key=row.dedupe_key,
    )


def _to_belief(row: BeliefRow) -> Belief:
    return Belief(
        id=row.id,
        run_id=row.run_id,
        agent_id=row.agent_id,
        subject=row.subject,
        predicate=row.predicate,
        object=row.object,
        confidence=row.confidence,
        evidence_memory_ids=tuple(UUID(str(value)) for value in row.evidence_memory_ids),
        updated_round=row.updated_round,
    )


class MemoryRepository(SQLAlchemyRepository):
    """Reads and writes for exactly one `(run_id, agent_id)`."""

    def __init__(self, session: AsyncSession, scope: MemoryScope) -> None:
        super().__init__(session)
        self._scope = scope

    @property
    def scope(self) -> MemoryScope:
        return self._scope

    def _scoped[T](self, statement: Select[T]) -> Select[T]:
        """The only place a memory query learns which agent it is for.

        Generic over what is selected so that narrowing a query to ids or a count
        still goes through the one filter — a second scoping helper would be a
        second thing to forget.
        """
        return statement.where(
            MemoryRow.run_id == self._scope.run_id,
            MemoryRow.agent_id == self._scope.agent_id,
        )

    # ------------------------------------------------------------------ writing

    async def add(self, memories: Sequence[Memory]) -> list[Memory]:
        """Insert memories, ignoring any whose dedupe key is already present.

        `ON CONFLICT DO NOTHING` rather than a prior `SELECT`: a replayed round
        recomputes the same keys, and checking first leaves a window in which two
        workers both find nothing and both insert. The unique constraint is the
        only arbiter that cannot be raced.

        Written in chunks, all inside the caller's transaction, so a large batch
        is still all-or-nothing. See `_INSERT_CHUNK` for why chunks exist at all.
        """
        rows = [self._row(memory) for memory in memories]
        if not rows:
            return []
        inserted: list[Memory] = []
        for start in range(0, len(rows), _INSERT_CHUNK):
            statement = (
                insert(MemoryRow)
                .values(rows[start : start + _INSERT_CHUNK])
                .on_conflict_do_nothing(constraint="uq_memories_dedupe")
                .returning(MemoryRow)
            )
            batch = (await self._session.execute(statement)).scalars().all()
            inserted.extend(_to_memory(row) for row in batch)
        return inserted

    def _row(self, memory: Memory) -> dict[str, object]:
        if memory.scope != self._scope:
            # A memory built for another agent cannot be written through this
            # repository, even by a caller who assembled it correctly elsewhere.
            raise ValueError(
                f"memory belongs to {memory.scope} but this repository is scoped to {self._scope}"
            )
        return {
            "id": memory.id,
            "run_id": memory.run_id,
            "agent_id": memory.agent_id,
            "kind": memory.kind,
            "text": memory.text,
            "importance": memory.importance,
            "round": memory.round,
            "source_event_ids": list(memory.source_event_ids),
            "provenance": memory.provenance,
            "access_count": memory.access_count,
            "last_accessed_round": memory.last_accessed_round,
            "decay": memory.decay,
            "valid_from": memory.valid_from,
            "valid_to": memory.valid_to,
            "superseded_by": memory.superseded_by,
            "embedding_model": memory.embedding_model,
            "dedupe_key": memory.dedupe_key,
        }

    async def set_embeddings(self, vectors: Mapping[UUID, Sequence[float]], *, model: str) -> int:
        """Attach vectors to rows already written, scoped like everything else."""
        if not vectors:
            return 0
        rows = (
            (
                await self._session.execute(
                    self._scoped(select(MemoryRow)).where(MemoryRow.id.in_(list(vectors)))
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            row.embedding = list(vectors[row.id])
            row.embedding_model = model
        return len(rows)

    async def close(self, memory_id: UUID, *, at_round: int, superseded_by: UUID | None) -> bool:
        """End a memory's validity in world time rather than deleting it.

        What makes the store answerable about the past: the row stays, and a
        question about an earlier round still sees it.
        """
        row = (
            await self._session.execute(
                self._scoped(select(MemoryRow)).where(MemoryRow.id == memory_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return False
        row.valid_to = at_round
        row.superseded_by = superseded_by
        return True

    async def link(
        self, source_id: UUID, target_id: UUID, kind: LinkKind, *, reason: str = ""
    ) -> MemoryLink | None:
        """Draw an edge between two memories **of this agent**.

        Both endpoints are checked against the scope, so a link cannot be the
        thing that joins two agents' memories together.
        """
        owned = set(
            (
                await self._session.execute(
                    self._scoped(select(MemoryRow.id)).where(
                        MemoryRow.id.in_([source_id, target_id])
                    )
                )
            )
            .scalars()
            .all()
        )
        if {source_id, target_id} - owned:
            return None
        link = MemoryLink(
            id=uuid4(), source_id=source_id, target_id=target_id, kind=kind, reason=reason
        )
        self._session.add(
            MemoryLinkRow(
                id=link.id,
                source_id=link.source_id,
                target_id=link.target_id,
                kind=link.kind,
                reason=link.reason,
            )
        )
        return link

    # ------------------------------------------------------------------ reading

    async def get(self, memory_id: UUID) -> Memory | None:
        row = (
            await self._session.execute(
                self._scoped(select(MemoryRow)).where(MemoryRow.id == memory_id)
            )
        ).scalar_one_or_none()
        return _to_memory(row) if row else None

    async def by_dedupe_key(self, key: str) -> Memory | None:
        row = (
            await self._session.execute(
                self._scoped(select(MemoryRow)).where(MemoryRow.dedupe_key == key)
            )
        ).scalar_one_or_none()
        return _to_memory(row) if row else None

    async def open_memories(self, *, limit: int = 100) -> list[Memory]:
        """What this agent currently holds to be true, newest round first."""
        statement = (
            self._scoped(select(MemoryRow))
            .where(MemoryRow.valid_to.is_(None), MemoryRow.superseded_by.is_(None))
            .order_by(MemoryRow.round.desc(), MemoryRow.id)
            .limit(limit)
        )
        return [_to_memory(row) for row in (await self._session.execute(statement)).scalars().all()]

    async def as_of(self, round_number: int, *, limit: int = 100) -> list[Memory]:
        """What this agent held to be true **at** a past round.

        The question bi-temporality exists to answer, and the reason revision
        closes rows instead of deleting them.

        **Three predicates, because the two clocks answer different questions.**
        `valid_from`/`valid_to` say when the remembered thing was true of the
        world; `round` says when this agent recorded it. "What did it know at
        round 4" needs both — and the `round` half was missing here until
        compaction wrote a summary with `valid_from = 1` at round 20 and an
        as-of query about round 4 returned it. The agent could not have held a
        summary that did not exist yet, and `nearest(as_of_round=...)` has
        filtered on `round` since 6.1 while this method did not: two ways of
        asking the same question that disagreed.
        """
        statement = (
            self._scoped(select(MemoryRow))
            .where(
                MemoryRow.round <= round_number,
                MemoryRow.valid_from <= round_number,
                (MemoryRow.valid_to.is_(None)) | (MemoryRow.valid_to > round_number),
            )
            .order_by(MemoryRow.round.desc(), MemoryRow.id)
            .limit(limit)
        )
        return [_to_memory(row) for row in (await self._session.execute(statement)).scalars().all()]

    async def search_text(
        self, query: str, *, as_of_round: int, from_round: int = 0, offset: int = 0, limit: int = 20
    ) -> list[Memory]:
        """Read-only literal substring search, including memories without embeddings.

        Analyst inspection must neither record an access nor change salience. The
        same bi-temporal bounds as as_of apply before pagination and text matching.
        """
        if not 0 <= offset <= 100_000 or not 1 <= limit <= 51 or not 0 <= from_round <= as_of_round:
            raise ValueError("invalid memory search bounds")
        statement = (
            self._scoped(select(MemoryRow))
            .where(
                MemoryRow.round <= as_of_round,
                MemoryRow.round >= from_round,
                MemoryRow.valid_from <= as_of_round,
                (MemoryRow.valid_to.is_(None)) | (MemoryRow.valid_to > as_of_round),
                MemoryRow.text.icontains(query, autoescape=True),
            )
            .order_by(MemoryRow.round.desc(), MemoryRow.id)
            .offset(offset)
            .limit(limit)
        )
        return [_to_memory(row) for row in (await self._session.execute(statement)).scalars().all()]

    async def count(self) -> int:
        statement = self._scoped(select(MemoryRow)).with_only_columns(func.count())
        return int((await self._session.execute(statement)).scalar_one())

    async def page(
        self, *, offset: int = 0, limit: int = 25, kind: str | None = None
    ) -> tuple[list[Memory], int]:
        """Every memory this agent wrote, closed ones included, newest round first.

        For the inspector, which shows the lifecycle (validity, supersession,
        decay) rather than what was true at one round. Read-only: it records no
        access, so browsing cannot change what retrieval ranks next.
        """
        if not 0 <= offset <= 100_000 or not 1 <= limit <= 100:
            raise ValueError("invalid memory page bounds")
        base = self._scoped(select(MemoryRow))
        if kind is not None:
            base = base.where(MemoryRow.kind == kind)
        total = int(
            (await self._session.execute(base.with_only_columns(func.count()))).scalar_one()
        )
        statement = (
            base.order_by(MemoryRow.round.desc(), MemoryRow.importance.desc(), MemoryRow.id)
            .offset(offset)
            .limit(limit)
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return [_to_memory(row) for row in rows], total

    async def source_events(self, memory_id: UUID) -> tuple[str, ...]:
        """Follow scoped evidence links; a reflection need not copy event ids."""
        pending = [memory_id]
        visited: set[UUID] = set()
        events: set[str] = set()
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            memory = await self.get(current)
            if memory is None:
                continue
            events.update(memory.source_event_ids)
            pending.extend(
                link.target_id
                for link in await self.links_from(current)
                if link.kind == "derived_from"
            )
        return tuple(sorted(events))

    async def links_from(self, memory_id: UUID) -> list[MemoryLink]:
        """Edges out of one of this agent's memories."""
        if await self.get(memory_id) is None:
            return []
        rows = (
            (
                await self._session.execute(
                    select(MemoryLinkRow).where(MemoryLinkRow.source_id == memory_id)
                )
            )
            .scalars()
            .all()
        )
        return [
            MemoryLink(
                id=row.id,
                source_id=row.source_id,
                target_id=row.target_id,
                kind=row.kind,
                reason=row.reason,
            )
            for row in rows
        ]

    # ------------------------------------------------------- nearest neighbours

    #: Nearest-neighbour retrieval for one agent, in two stages **on purpose**.
    #:
    #: `AS MATERIALIZED` forces the namespace restriction to be evaluated before
    #: anything is ordered, so the distance comparison only ever runs over this
    #: agent's open memories — a couple of thousand rows, which Postgres scans
    #: exactly in about a millisecond.
    #:
    #: Without the fence the planner is free to answer the ordering from a vector
    #: index if one exists, and 5.3 measured what that costs here: an HNSW index
    #: walks a graph it cannot filter, so a search that returns 20 candidates from
    #: 50,000 rows keeps only the one or two that belong to this agent. Recall at
    #: `ef_search=20` was **0.068** — it silently drops nineteen of every twenty
    #: correct memories, and an agent reasoning from a twentieth of its memory
    #: looks thoughtful rather than broken.
    #:
    #: No such index is created today, exactly because of that measurement. The
    #: fence is here so that adding one later for some other query — a whole-run
    #: search, where it genuinely wins — cannot quietly degrade this one.
    _NEAREST = text(
        f"""
        WITH scoped AS MATERIALIZED (
            SELECT *
            FROM memories
            WHERE run_id = :run_id AND agent_id = :agent_id
              AND valid_to IS NULL AND superseded_by IS NULL
        )
        SELECT *, embedding <=> CAST(:vector AS halfvec({EMBEDDING_DIMENSIONS})) AS distance
        FROM scoped
        WHERE embedding IS NOT NULL
        ORDER BY distance, round DESC, dedupe_key
        LIMIT :limit
        """
    )

    #: The same query asked *of a past round*, which is the one retrieval the
    #: simulation actually issues: an agent acting in round `t` may only see what
    #: it knew by round `t`.
    #:
    #: Three predicates, and all three are needed. `round <= :as_of` excludes
    #: memories recorded later. `valid_from <= :as_of` excludes memories about a
    #: state of the world that had not begun. `valid_to IS NULL OR valid_to >
    #: :as_of` *includes* memories that were later retired — they were believed
    #: then, which is the whole reason 5.1 gave memories two clocks and closed
    #: rows instead of deleting them.
    #:
    #: Note what is deliberately absent: `superseded_by IS NULL`. A memory
    #: superseded in round 11 was still what the agent believed in round 6, so
    #: filtering on it would answer a question about the past with the present's
    #: opinions. The validity window already excludes anything closed by then.
    _NEAREST_AS_OF = text(
        f"""
        WITH scoped AS MATERIALIZED (
            SELECT *
            FROM memories
            WHERE run_id = :run_id AND agent_id = :agent_id
              AND round <= :as_of
              AND valid_from <= :as_of
              AND (valid_to IS NULL OR valid_to > :as_of)
        )
        SELECT *, embedding <=> CAST(:vector AS halfvec({EMBEDDING_DIMENSIONS})) AS distance
        FROM scoped
        WHERE embedding IS NOT NULL
        ORDER BY distance, round DESC, dedupe_key
        LIMIT :limit
        """
    )

    #: Hybrid retrieval: dense and keyword in one statement, fused by RRF.
    #:
    #: **One definition of "what this agent knew by round t", shared by both
    #: halves.** The `scoped` CTE is computed once and both the vector and
    #: keyword searches run over it. The alternative — repeating the filter
    #: predicate in each half so each can reach its own index — is faster by
    #: about a millisecond and duplicates the one predicate in this system that
    #: must never be wrong. The roadmap calls leaking a future round the subtlest
    #: bug in the project; writing its guard twice is how that bug gets written.
    #:
    #: **`AS MATERIALIZED` is doing two jobs here.** It shares the work, and it
    #: fences the planner out of the vector ordering — 5.3 measured that an HNSW
    #: index under this filter returns recall 0.068, so if one is ever added for
    #: a whole-run search it must not be reachable from here.
    #:
    #: **RRF rather than a weighted sum of scores.** A cosine similarity and a
    #: `ts_rank` are different units on different scales with different
    #: distributions; normalising them into comparability means choosing a
    #: normalisation, and that choice silently decides the ranking. Fusing on
    #: *rank* throws the magnitudes away and keeps only the orderings, which is
    #: the one thing the two halves agree on the meaning of. `1/(k + rank)` with
    #: k=60 is the standard form: large enough that the top few ranks are not
    #: wildly dominant, small enough that rank 1 still beats rank 20.
    #:
    #: A memory found by only one half keeps that half's contribution and scores
    #: zero for the other, via the full outer join — which is the behaviour that
    #: lets an exact keyword match surface something dense retrieval ranked
    #: nowhere, and vice versa.
    #: **Ties are broken on `(round DESC, dedupe_key)`, never on `id`.**
    #: RRF scores collide often — a memory found only by the dense half at rank 3
    #: and one found only by the keyword half at rank 3 score identically — so the
    #: tie-break decides real orderings, not edge cases. `id` is a random UUID, so
    #: ranking on it makes the same query over the same corpus return a different
    #: order after a reload: measured, it moved one probe's nDCG from 0.526 to
    #: 0.351 between two runs of an unchanged suite. `dedupe_key` is derived from
    #: the agent, the source events and the text, so it is stable for the life of
    #: the memory; preferring the later round first is also the better answer when
    #: two memories are otherwise equally good.
    _HYBRID = text(
        f"""
        WITH scoped AS MATERIALIZED (
            SELECT *
            FROM memories
            WHERE run_id = :run_id AND agent_id = :agent_id
              AND round <= :as_of
              AND valid_from <= :as_of
              AND (valid_to IS NULL OR valid_to > :as_of)
        ),
        asked AS (
            SELECT websearch_to_tsquery('english', :keywords) AS query
        ),
        vector_hits AS (
            SELECT
                id,
                row_number() OVER (
                    ORDER BY
                        embedding <=> CAST(:vector AS halfvec({EMBEDDING_DIMENSIONS})),
                        round DESC,
                        dedupe_key
                ) AS rank
            FROM scoped
            WHERE embedding IS NOT NULL
            ORDER BY
                embedding <=> CAST(:vector AS halfvec({EMBEDDING_DIMENSIONS})),
                round DESC,
                dedupe_key
            LIMIT :candidates
        ),
        keyword_hits AS (
            SELECT
                scoped.id,
                row_number() OVER (
                    ORDER BY
                        ts_rank(scoped.search, asked.query) DESC,
                        scoped.round DESC,
                        scoped.dedupe_key
                ) AS rank
            FROM scoped, asked
            WHERE scoped.search @@ asked.query
            ORDER BY
                ts_rank(scoped.search, asked.query) DESC,
                scoped.round DESC,
                scoped.dedupe_key
            LIMIT :candidates
        ),
        fused AS (
            SELECT
                COALESCE(v.id, k.id) AS id,
                COALESCE(1.0 / (:rrf_k + v.rank), 0.0)
                    + COALESCE(1.0 / (:rrf_k + k.rank), 0.0) AS score,
                v.rank AS vector_rank,
                k.rank AS keyword_rank
            FROM vector_hits v
            FULL OUTER JOIN keyword_hits k ON v.id = k.id
        )
        SELECT scoped.*, fused.score, fused.vector_rank, fused.keyword_rank
        FROM fused
        JOIN scoped ON scoped.id = fused.id
        ORDER BY fused.score DESC, scoped.round DESC, scoped.dedupe_key
        LIMIT :limit
        """
    )

    async def hybrid(
        self,
        embedding: Sequence[float],
        keywords: str,
        *,
        as_of_round: int,
        limit: int = 30,
        candidates: int = 30,
        rrf_k: int = 60,
    ) -> list[FusedHit]:
        """Dense and keyword search over one agent's memories, fused by rank.

        `keywords` is a `websearch_to_tsquery` expression, not raw prose: that
        function ANDs its terms, so a question asked verbatim matches nothing.
        Building the disjunction is the caller's job because it is a retrieval
        decision rather than a storage one — see `keyword_query`.

        An empty `keywords` is safe and means "dense only": Postgres returns an
        empty tsquery, which matches nothing, so the keyword half contributes no
        ranks rather than erroring.
        """
        if len(embedding) != EMBEDDING_DIMENSIONS:
            raise ValueError(f"expected {EMBEDDING_DIMENSIONS} dimensions, got {len(embedding)}")
        rows = (
            await self._session.execute(
                self._HYBRID,
                {
                    "run_id": self._scope.run_id,
                    "agent_id": self._scope.agent_id,
                    "vector": "[" + ",".join(repr(float(value)) for value in embedding) + "]",
                    "keywords": keywords,
                    "as_of": as_of_round,
                    "limit": limit,
                    "candidates": candidates,
                    "rrf_k": rrf_k,
                },
            )
        ).all()
        return [
            FusedHit(
                memory=_to_memory(cast(MemoryRow, row)),
                score=float(row.score),
                vector_rank=row.vector_rank,
                keyword_rank=row.keyword_rank,
            )
            for row in rows
        ]

    async def nearest(
        self, embedding: Sequence[float], *, limit: int = 10, as_of_round: int | None = None
    ) -> list[tuple[Memory, float]]:
        """This agent's memories closest to `embedding`, nearest first.

        With `as_of_round`, answers as of that round: only what the agent knew by
        then, including memories later retired. Without it, answers from what is
        currently held. Retrieval during a run always passes it — an agent that
        can see the next round's memories is not a better agent, it is a
        simulation whose results mean nothing.

        Returns cosine distances alongside the memories, because Phase 6 scores
        on them and recomputing a distance the database already calculated is
        both slower and a second chance to disagree with it.

        Rows with no vector yet are skipped rather than sorted last: a memory
        written this round but not yet embedded is not "infinitely far away", it
        is simply not comparable, and a null would sort into the results.
        """
        if not embedding:
            return []
        if len(embedding) != EMBEDDING_DIMENSIONS:
            # Caught here rather than by Postgres, which would report a type
            # mismatch naming neither the caller nor the model that produced it.
            raise ValueError(f"expected {EMBEDDING_DIMENSIONS} dimensions, got {len(embedding)}")
        parameters: dict[str, object] = {
            "run_id": self._scope.run_id,
            "agent_id": self._scope.agent_id,
            "vector": "[" + ",".join(repr(float(value)) for value in embedding) + "]",
            "limit": limit,
        }
        statement = self._NEAREST
        if as_of_round is not None:
            statement = self._NEAREST_AS_OF
            parameters["as_of"] = as_of_round
        rows = (await self._session.execute(statement, parameters)).all()
        # The text query selects every column of `memories`, so each row carries
        # the same attribute names the ORM row does and maps the same way.
        return [(_to_memory(cast(MemoryRow, row)), float(row.distance)) for row in rows]

    # ------------------------------------------------------- consolidation

    #: Near-duplicate pairs within one agent, found by the database.
    #:
    #: A self-join on the vector column, which is the right place for it: 2,000
    #: memories is two million pairs, and pgvector compares them with SIMD while
    #: Python would need two million round trips or two million list operations.
    #:
    #: `a.id < b.id` gives each pair once and in a stable order — without it every
    #: pair appears twice and the union-find upstream does twice the work for the
    #: same answer. Only open memories are considered: merging something already
    #: superseded would re-close a closed row and move its `valid_to` forward.
    _DUPLICATE_PAIRS = text(
        """
        SELECT a.id AS left_id, b.id AS right_id, a.embedding <=> b.embedding AS distance
        FROM memories a
        JOIN memories b
          ON b.run_id = a.run_id
         AND b.agent_id = a.agent_id
         AND a.id < b.id
        WHERE a.run_id = :run_id AND a.agent_id = :agent_id
          AND a.embedding IS NOT NULL AND b.embedding IS NOT NULL
          AND a.valid_to IS NULL AND a.superseded_by IS NULL
          AND b.valid_to IS NULL AND b.superseded_by IS NULL
          AND a.kind = b.kind
          AND a.embedding <=> b.embedding <= :threshold
        ORDER BY distance, a.id, b.id
        LIMIT :limit
        """
    )

    async def duplicate_pairs(
        self, *, threshold: float, limit: int = 500
    ) -> list[tuple[UUID, UUID, float]]:
        """Pairs of this agent's memories closer than `threshold`.

        Restricted to pairs of the same `kind`: an observation and the reflection
        drawn from it can sit very close in embedding space, and merging them
        would destroy the distinction 7.1's depth accounting rests on.
        """
        rows = (
            await self._session.execute(
                self._DUPLICATE_PAIRS,
                {
                    "run_id": self._scope.run_id,
                    "agent_id": self._scope.agent_id,
                    "threshold": threshold,
                    "limit": limit,
                },
            )
        ).all()
        return [(row.left_id, row.right_id, float(row.distance)) for row in rows]

    async def absorb(
        self,
        survivor_id: UUID,
        duplicate_ids: Sequence[UUID],
        *,
        at_round: int,
        source_events: Sequence[str],
        reason: str,
    ) -> int:
        """Merge duplicates into a survivor, keeping every source event.

        The survivor inherits the union of event ids, so the provenance of the
        rows that disappear from retrieval is not lost — a report tracing a
        finding back to events still reaches all of them. The duplicates are
        closed and linked `merged_into`, never deleted.

        Returns how many duplicates were actually absorbed; a duplicate outside
        this agent's scope is ignored rather than merged, because a merge across
        namespaces would join two agents' memories into one.
        """
        survivor = (
            await self._session.execute(
                self._scoped(select(MemoryRow)).where(MemoryRow.id == survivor_id)
            )
        ).scalar_one_or_none()
        if survivor is None:
            return 0
        survivor.source_event_ids = sorted({*survivor.source_event_ids, *source_events})
        survivor.provenance = {**survivor.provenance, "merge_reason": reason}

        absorbed = 0
        for duplicate_id in duplicate_ids:
            if duplicate_id == survivor_id:
                continue
            if await self.close(duplicate_id, at_round=at_round, superseded_by=survivor_id):
                await self.link(duplicate_id, survivor_id, "merged_into", reason=reason)
                absorbed += 1
        return absorbed

    async def candidates_for_consolidation(self, *, as_of_round: int) -> list[MemoryRow]:
        """This agent's open memories as of a round, oldest first.

        Oldest first because compaction reads from the old end, and a stable
        order makes a plan reproducible — which matters because the summary's
        dedupe key is derived from the memories it covers.
        """
        statement = (
            self._scoped(select(MemoryRow))
            .where(
                MemoryRow.round <= as_of_round,
                MemoryRow.valid_to.is_(None),
                MemoryRow.superseded_by.is_(None),
            )
            .order_by(MemoryRow.round, MemoryRow.id)
        )
        return list((await self._session.execute(statement)).scalars().all())

    # --------------------------------------------------------- access & decay

    #: Record a round's retrievals and recompute decay, in one statement.
    #:
    #: **One statement for the whole round, not one per memory.** Retrieval is on
    #: the critical path of a turn — eight memories per retrieval, sixteen agents,
    #: 128 round trips a round if each access were its own `UPDATE`, every one of
    #: them inside the window an agent is waiting to think. The accesses are
    #: buffered by `AccessLog` and land here together.
    #:
    #: Decay is computed in SQL from the columns being updated, so the stored
    #: value is always consistent with the counts that produced it. Computing it
    #: in Python would mean reading every row, deciding, and writing back — three
    #: times the work and a window in which the two disagree.
    #:
    #: `GREATEST`/`LEAST` enforce the floor and ceiling here as well as in Python:
    #: a memory at zero decay can never be retrieved and so can never recover,
    #: which is deletion by arithmetic, and this layer does not delete.
    _RECORD_ACCESS = text(
        """
        UPDATE memories AS m
        SET access_count = m.access_count + v.rounds_used,
            last_accessed_round = GREATEST(
                COALESCE(m.last_accessed_round, 0), v.last_round
            ),
            decay = GREATEST(CAST(:floor AS float8), LEAST(CAST(:ceiling AS float8),
                EXP(-CAST(:lam AS float8) * GREATEST(0, CAST(:as_of AS int) - GREATEST(
                    COALESCE(m.last_accessed_round, 0), v.last_round
                )))
                * (1.0 + CAST(:boost AS float8) * LN(1.0 + m.access_count + v.rounds_used))
            ))
        FROM (
            SELECT
                (value ->> 'id')::uuid AS id,
                (value ->> 'rounds')::int AS rounds_used,
                (value ->> 'last')::int AS last_round
            FROM jsonb_array_elements(CAST(:batch AS jsonb))
        ) AS v
        WHERE m.id = v.id
          AND m.run_id = :run_id
          AND m.agent_id = :agent_id
        """
    )

    async def record_access(
        self,
        accesses: Mapping[UUID, tuple[int, int]],
        *,
        as_of_round: int,
        lam: float,
        boost: float,
        floor: float,
        ceiling: float = 1.0,
    ) -> int:
        """Apply a buffered round of retrievals. Returns rows updated.

        Scoped like every other write here, so a buffered access for another
        agent's memory updates nothing rather than reaching across the
        namespace — which matters because the buffer is a plain dict and the one
        thing a dict cannot enforce is whose ids are in it.
        """
        if not accesses:
            return 0
        batch = json.dumps(
            [
                {"id": str(memory_id), "rounds": rounds, "last": last}
                for memory_id, (rounds, last) in accesses.items()
            ]
        )
        # `CursorResult` carries `rowcount`; the generic `Result` protocol does
        # not, so the cast is the honest way to read it rather than a wrapper.
        result = cast(
            CursorResult[Any],
            await self._session.execute(
                self._RECORD_ACCESS,
                {
                    "batch": batch,
                    "run_id": self._scope.run_id,
                    "agent_id": self._scope.agent_id,
                    "as_of": as_of_round,
                    "lam": lam,
                    "boost": boost,
                    "floor": floor,
                    "ceiling": ceiling,
                },
            ),
        )
        return int(result.rowcount or 0)

    async def decay_for_all(
        self, *, as_of_round: int, lam: float, boost: float, floor: float
    ) -> int:
        """Recompute decay for every memory this agent holds.

        Run once at the end of a round rather than on access, because a memory
        decays by *not* being retrieved and nothing touches an unretrieved row.
        Without this pass decay would only ever be recalculated for memories that
        were used — which is precisely backwards.
        """
        statement = text(
            """
            UPDATE memories
            SET decay = GREATEST(CAST(:floor AS float8), LEAST(1.0,
                EXP(-CAST(:lam AS float8) * GREATEST(
                    0, CAST(:as_of AS int) - COALESCE(last_accessed_round, round)
                ))
                * (1.0 + CAST(:boost AS float8) * LN(1.0 + access_count))
            ))
            WHERE run_id = :run_id AND agent_id = :agent_id
              AND round <= CAST(:as_of AS int)
            """
        )
        result = cast(
            CursorResult[Any],
            await self._session.execute(
                statement,
                {
                    "run_id": self._scope.run_id,
                    "agent_id": self._scope.agent_id,
                    "as_of": as_of_round,
                    "lam": lam,
                    "boost": boost,
                    "floor": floor,
                },
            ),
        )
        return int(result.rowcount or 0)

    # ------------------------------------------------------- beliefs and core

    async def upsert_belief(self, belief: Belief) -> Belief:
        """Revise a held belief, or file it for the first time.

        Keyed on `(subject, predicate)`, which is what makes revision an update:
        a confidence that moves is the same belief, not a competing one.
        """
        if belief.scope != self._scope:
            raise ValueError(f"belief belongs to {belief.scope}, not {self._scope}")
        values = {
            "id": belief.id,
            "run_id": belief.run_id,
            "agent_id": belief.agent_id,
            "subject": belief.subject,
            "predicate": belief.predicate,
            "object": belief.object,
            "confidence": belief.confidence,
            "evidence_memory_ids": [str(value) for value in belief.evidence_memory_ids],
            "updated_round": belief.updated_round,
        }
        statement = (
            insert(BeliefRow)
            .values(values)
            .on_conflict_do_update(
                constraint="uq_beliefs_claim",
                set_={
                    "object": values["object"],
                    "confidence": values["confidence"],
                    "evidence_memory_ids": values["evidence_memory_ids"],
                    "updated_round": values["updated_round"],
                },
            )
            .returning(BeliefRow)
        )
        return _to_belief((await self._session.execute(statement)).scalar_one())

    async def beliefs(self) -> list[Belief]:
        statement = (
            select(BeliefRow)
            .where(
                BeliefRow.run_id == self._scope.run_id,
                BeliefRow.agent_id == self._scope.agent_id,
            )
            .order_by(BeliefRow.subject, BeliefRow.predicate)
        )
        return [_to_belief(row) for row in (await self._session.execute(statement)).scalars().all()]

    async def belief_for_update(self, belief_id: UUID) -> Belief | None:
        statement = (
            select(BeliefRow)
            .where(
                BeliefRow.run_id == self._scope.run_id,
                BeliefRow.agent_id == self._scope.agent_id,
                BeliefRow.id == belief_id,
            )
            .with_for_update()
        )
        row = (await self._session.execute(statement)).scalar_one_or_none()
        return _to_belief(row) if row else None

    async def record_belief_event(self, event: Event) -> None:
        from app.domain.stream import StreamMessage
        from app.infra.repositories.stream import StreamRepository

        if event.actor_id != self._scope.agent_id or event.visibility != "private":
            raise ValueError("belief events must be private to this repository's agent")
        previous = (
            await self._session.execute(
                select(BeliefEventRow.id)
                .where(
                    BeliefEventRow.run_id == self._scope.run_id,
                    BeliefEventRow.agent_id == self._scope.agent_id,
                    BeliefEventRow.event["payload"]["belief_id"].astext
                    == event.payload["belief_id"],
                )
                .order_by(BeliefEventRow.sequence.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        event = event.model_copy(
            update={"payload": {**event.payload, "previous_event_id": previous}}
        )
        await self._session.execute(
            insert(BeliefEventRow)
            .values(
                id=event.id,
                run_id=self._scope.run_id,
                agent_id=self._scope.agent_id,
                round=event.round,
                event=event.model_dump(mode="json"),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        await StreamRepository(self._session, self._scope.run_id).append(
            [
                StreamMessage(
                    key=f"belief:{event.id}",
                    kind="belief_changed",
                    round_number=event.round,
                    data=event.model_dump(mode="json"),
                )
            ]
        )

    async def belief_events(self, *, as_of_round: int) -> list[Event]:
        statement = (
            select(BeliefEventRow)
            .where(
                BeliefEventRow.run_id == self._scope.run_id,
                BeliefEventRow.agent_id == self._scope.agent_id,
                BeliefEventRow.round <= as_of_round,
            )
            .order_by(BeliefEventRow.round, BeliefEventRow.sequence)
        )
        return [
            Event.model_validate(row.event)
            for row in (await self._session.execute(statement)).scalars()
        ]

    async def core_memory(self) -> CoreMemory:
        """This agent's always-in-context block, empty if it has never been set."""
        row = await self._session.get(
            AgentCoreMemoryRow, (self._scope.run_id, self._scope.agent_id)
        )
        if row is None:
            return CoreMemory(run_id=self._scope.run_id, agent_id=self._scope.agent_id)
        return CoreMemory(
            run_id=row.run_id,
            agent_id=row.agent_id,
            block=row.block,
            updated_round=row.updated_round,
        )

    async def write_core_memory(self, block: str, *, at_round: int) -> CoreMemory:
        """Replace the block. The agent edits this itself, so the cap is enforced
        by the domain object before the database ever sees it."""
        core = CoreMemory(
            run_id=self._scope.run_id,
            agent_id=self._scope.agent_id,
            block=block,
            updated_round=at_round,
        )
        statement = insert(AgentCoreMemoryRow).values(
            run_id=core.run_id,
            agent_id=core.agent_id,
            block=core.block,
            updated_round=core.updated_round,
        )
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=["run_id", "agent_id"],
                set_={"block": core.block, "updated_round": core.updated_round},
            )
        )
        return core
