"""The frozen Phase 8 evidence survives actual scoped Postgres reads."""

from uuid import uuid4

import pytest
from app.core.config import Settings
from app.domain.memory import MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository

from tests.evals.memory_cases import load_suite

pytestmark = pytest.mark.integration


async def test_frozen_labels_match_database_visibility_at_every_question(database: Settings):
    suite = load_suite()
    run = uuid4()
    rows = suite.materialize(run)
    db = Database(database.database_url, pool_size=2, max_overflow=0)
    try:
        async with db.session() as session:
            for agent in suite.corpus.agents:
                repo = MemoryRepository(session, MemoryScope(run_id=run, agent_id=agent))
                own = [m for m in rows.values() if m.agent_id == agent]
                assert len(await repo.add(own)) == len(own)
                assert await repo.add(own) == []
            await session.commit()
            for q in (*suite.probes, *suite.questions):
                repo = MemoryRepository(session, MemoryScope(run_id=run, agent_id=q.agent))
                actual = {m.id for m in await repo.as_of(q.round, limit=1000)}
                expected = {
                    rows[m.id].id for m in suite.corpus.memories if m.eligible(q.agent, q.round)
                }
                assert actual == expected, q.id
                empty = MemoryRepository(session, MemoryScope(run_id=uuid4(), agent_id=q.agent))
                assert await empty.as_of(q.round) == []
            seller = MemoryRepository(session, MemoryScope(run_id=run, agent_id="seller1"))
            buyer = MemoryRepository(session, MemoryScope(run_id=run, agent_id="buyer1"))
            audit = rows["dm_audit_seller1"].id
            assert await seller.source_events(audit) == ("dm_audit",)
            assert await buyer.get(audit) is None
    finally:
        await db.dispose()
