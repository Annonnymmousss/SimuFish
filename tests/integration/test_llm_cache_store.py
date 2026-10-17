"""The persisted response cache — what makes `replay_only` work across processes."""

from __future__ import annotations

import pytest
from app.core.config import Settings
from app.infra.db import Database
from app.infra.repositories.llm_cache import PostgresCacheStore
from app.llm.base import ChatMessage, ChatRequest, ChatResponse, Usage
from app.llm.cache import ResponseCache, cache_key
from app.llm.errors import CacheMissError
from app.llm.registry import MODEL_SPECS

pytestmark = pytest.mark.integration

SPEC = MODEL_SPECS["openai/gpt-oss-20b"]
REQUEST = ChatRequest(messages=(ChatMessage(role="user", content="why churn?"),))
RESPONSE = ChatResponse(
    text="the price rose",
    model=SPEC.name,
    provider="groq",
    usage=Usage(input_tokens=11, output_tokens=4),
    latency_ms=734.0,
    finish_reason="stop",
)


@pytest.fixture
async def store(database: Settings):
    db = Database(database.database_url, pool_size=2, max_overflow=0)
    try:
        yield PostgresCacheStore(db)
    finally:
        await db.dispose()


async def test_a_recording_round_trips_through_postgres(store: PostgresCacheStore) -> None:
    cache = ResponseCache("cache_first", store)
    assert await cache.get(SPEC, REQUEST) is None

    await cache.put(SPEC, REQUEST, RESPONSE)
    replayed = await cache.get(SPEC, REQUEST)

    assert replayed is not None
    assert replayed.text == "the price rose"
    assert (replayed.usage.input_tokens, replayed.usage.output_tokens) == (11, 4)
    assert replayed.finish_reason == "stop"
    assert replayed.metadata["cache_hit"] is True


async def test_a_second_process_replays_the_first_process_recording(
    store: PostgresCacheStore,
) -> None:
    await ResponseCache("live", store).put(SPEC, REQUEST, RESPONSE)

    offline = ResponseCache("replay_only", store)
    replayed = await offline.get(SPEC, REQUEST)
    assert replayed is not None and replayed.text == "the price rose"

    other = ChatRequest(messages=(ChatMessage(role="user", content="unrecorded"),))
    assert await offline.get(SPEC, other) is None
    assert isinstance(offline.miss(SPEC, other), CacheMissError)


async def test_re_recording_upserts_instead_of_failing(store: PostgresCacheStore) -> None:
    cache = ResponseCache("cache_first", store)
    await cache.put(SPEC, REQUEST, RESPONSE)
    await cache.put(
        SPEC,
        REQUEST,
        ChatResponse(
            text="re-recorded",
            model=SPEC.name,
            provider="groq",
            usage=Usage(input_tokens=1, output_tokens=1),
            latency_ms=1.0,
        ),
    )
    replayed = await cache.get(SPEC, REQUEST)
    assert replayed is not None and replayed.text == "re-recorded"


async def test_hits_are_counted_so_dead_fixtures_are_visible(store: PostgresCacheStore) -> None:
    await store.put(
        cache_key(SPEC, REQUEST),
        {
            "model": SPEC.name,
            "provider": "groq",
            "text": "x",
            "finish_reason": "stop",
            "truncated": False,
            "input_tokens": 1,
            "output_tokens": 1,
            "estimated_usage": False,
            "latency_ms": 1.0,
            "request": {"messages": [["user", "why churn?"]]},
        },
    )
    for _ in range(3):
        assert await store.get(cache_key(SPEC, REQUEST)) is not None

    async with store._db.session() as session:
        from app.infra.models import LLMCacheRow
        from sqlalchemy import select

        row = (
            await session.execute(
                select(LLMCacheRow).where(LLMCacheRow.key == cache_key(SPEC, REQUEST))
            )
        ).scalar_one()
        assert row.hits == 3
        assert row.last_used_at is not None
