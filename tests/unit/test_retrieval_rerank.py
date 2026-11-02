"""The reranker: caching, degradation, and the wide-in-narrow-out contract.

The model itself is exercised by the probe evals, which need a real
cross-encoder. What is tested here is everything around it — the parts that
decide whether a failure costs a ranking or a run.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import pytest
from app.core.config import Settings
from app.domain.memory import Memory
from app.memory.rerank import CrossEncoderReranker, build_reranker, cache_key, confidence
from app.memory.retrieval import (
    DEFAULT_CANDIDATES,
    RerankingRetriever,
    RetrievalRequest,
    Retrieved,
)

RUN = uuid.uuid4()


def memory(text: str) -> Memory:
    return Memory(
        id=uuid.uuid4(),
        run_id=RUN,
        agent_id="buyer_1",
        kind="observation",
        text=text,
        importance=5,
        round=3,
        valid_from=3,
        dedupe_key=f"key-{text[:24]}",
    )


class FakeCandidates:
    """A retriever whose output order is known, so a reordering is visible."""

    name = "fake"

    def __init__(self, texts: Sequence[str]) -> None:
        self._texts = list(texts)
        self.asked_for: list[int] = []

    async def retrieve(self, request: RetrievalRequest) -> list[Retrieved]:
        self.asked_for.append(request.limit)
        return [
            Retrieved(memory=memory(text), score=1.0 - index / 100, components={"relevance": 0.5})
            for index, text in enumerate(self._texts[: request.limit])
        ]


class ScriptedReranker:
    model = "scripted"

    def __init__(self, *logits: float, calls: int = 0) -> None:
        self._logits = list(logits)
        self.calls = calls

    async def scores(self, query: str, documents: Sequence[str]) -> list[float]:
        self.calls += 1
        return list(self._logits)


class BrokenReranker:
    model = "broken"

    async def scores(self, query: str, documents: Sequence[str]) -> list[float]:
        raise RuntimeError("model could not be loaded")


# ------------------------------------------------------------------ the cache


def test_the_key_covers_everything_the_answer_depends_on() -> None:
    assert cache_key("m", "q", ["a"]) != cache_key("m", "q", ["b"])
    assert cache_key("m", "q", ["a"]) != cache_key("m", "other", ["a"])
    assert cache_key("m", "q", ["a"]) != cache_key("other", "q", ["a"])
    assert cache_key("m", "q", ["a", "b"]) == cache_key("m", "q", ["a", "b"])


def test_the_key_depends_on_candidate_order() -> None:
    """Reranking is a function of the shortlist as presented. This model happens
    to be order-independent; hashing the order costs nothing and avoids relying
    on that."""
    assert cache_key("m", "q", ["a", "b"]) != cache_key("m", "q", ["b", "a"])


def test_the_key_cannot_be_confused_by_concatenation() -> None:
    """Without a separator, ["ab", "c"] and ["a", "bc"] would hash alike."""
    assert cache_key("m", "q", ["ab", "c"]) != cache_key("m", "q", ["a", "bc"])


async def test_an_identical_question_is_answered_from_the_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A replayed round, or a re-run of the probe suite, asks the same thing. The
    pair is deterministic given the model, so the cache cannot be stale."""
    calls = 0

    class Encoder:
        def __init__(self, model: str) -> None:
            pass

        def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
            nonlocal calls
            calls += 1
            return [1.0] * len(documents)

    monkeypatch.setattr("fastembed.rerank.cross_encoder.TextCrossEncoder", Encoder, raising=False)
    reranker = CrossEncoderReranker("test-model")

    first = await reranker.scores("q", ["a", "b"])
    second = await reranker.scores("q", ["a", "b"])

    assert first == second
    assert calls == 1
    assert (reranker.hits, reranker.misses) == (1, 1)


async def test_the_cache_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """A long-running process must not hold every query it has ever seen."""

    class Encoder:
        def __init__(self, model: str) -> None:
            pass

        def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
            return [1.0] * len(documents)

    monkeypatch.setattr("fastembed.rerank.cross_encoder.TextCrossEncoder", Encoder, raising=False)
    reranker = CrossEncoderReranker("test-model", cache_entries=2)

    for index in range(4):
        await reranker.scores(f"q{index}", ["a"])
    await reranker.scores("q0", ["a"])

    assert reranker.misses == 5, "the oldest entry was evicted and recomputed"


async def test_an_empty_shortlist_asks_nothing() -> None:
    reranker = CrossEncoderReranker("test-model")

    assert await reranker.scores("q", []) == []
    assert not reranker.loaded


# -------------------------------------------------------------- the squashing


def test_a_logit_becomes_a_score_in_the_unit_interval() -> None:
    """Measured range on this corpus is about -11 to +8, which a weighted sum
    could not use."""
    assert confidence(0.0) == 0.5
    assert 0.99 < confidence(7.5) < 1.0
    assert 0.0 < confidence(-11.4) < 0.01


def test_squashing_is_stable_at_large_negative_logits() -> None:
    """The naive form overflows; this one does not."""
    assert confidence(-800.0) == pytest.approx(0.0)
    assert confidence(800.0) == pytest.approx(1.0)


def test_squashing_preserves_order() -> None:
    logits = [-11.0, -2.0, 0.0, 3.0, 7.0]

    assert [confidence(value) for value in logits] == sorted(confidence(value) for value in logits)


# ----------------------------------------------------------- the retriever


async def test_the_shortlist_is_gathered_wide_and_returned_narrow() -> None:
    """The roadmap's pitfall: reranking the top five reorders nothing, and the
    memory that should win may be twentieth."""
    candidates = FakeCandidates([f"memory {index}" for index in range(30)])
    reranker = ScriptedReranker(*[float(index) for index in range(30)])

    results = await RerankingRetriever(candidates, reranker).retrieve(
        RetrievalRequest(query="q", as_of_round=9, limit=8)
    )

    assert candidates.asked_for == [DEFAULT_CANDIDATES], "it asked for thirty"
    assert len(results) == 8, "and returned eight"
    assert results[0].memory.text == "memory 29", "the highest logit first"


async def test_the_order_comes_from_the_reranker_not_the_candidate_source() -> None:
    candidates = FakeCandidates(["first", "second", "third"])
    reranker = ScriptedReranker(0.0, 5.0, 1.0)

    results = await RerankingRetriever(candidates, reranker).retrieve(
        RetrievalRequest(query="q", as_of_round=9, limit=3)
    )

    assert [result.memory.text for result in results] == ["second", "third", "first"]


async def test_the_raw_logit_survives_alongside_the_squashed_score() -> None:
    """Two candidates at +7 and +11 both read as 1.0 once squashed, while the
    model is quite clear about which it prefers."""
    candidates = FakeCandidates(["a", "b"])
    reranker = ScriptedReranker(11.0, 7.0)

    results = await RerankingRetriever(candidates, reranker).retrieve(
        RetrievalRequest(query="q", as_of_round=9, limit=2)
    )

    assert results[0].components["rerank_logit"] == 11.0
    assert results[0].components["rerank_rank"] == 1.0
    assert results[0].score == pytest.approx(results[1].score, abs=1e-3), "both saturate"
    assert results[0].components["relevance"] == 0.5, "the earlier stage's parts are kept"


async def test_a_reranker_that_fails_leaves_the_order_it_was_given() -> None:
    """A reranker improves a ranking that already works, so it must not be able
    to make retrieval fail."""
    candidates = FakeCandidates(["first", "second", "third"])

    results = await RerankingRetriever(candidates, BrokenReranker()).retrieve(
        RetrievalRequest(query="q", as_of_round=9, limit=2)
    )

    assert [result.memory.text for result in results] == ["first", "second"]


async def test_a_reranker_that_returns_the_wrong_count_is_ignored() -> None:
    """Either the model is unavailable or it disagreed about how many documents
    it was given. Zipping mismatched lists would attach scores to the wrong
    memories, which is worse than not reranking."""
    candidates = FakeCandidates(["first", "second", "third"])
    reranker = ScriptedReranker(1.0)

    results = await RerankingRetriever(candidates, reranker).retrieve(
        RetrievalRequest(query="q", as_of_round=9, limit=3)
    )

    assert [result.memory.text for result in results] == ["first", "second", "third"]


async def test_an_empty_candidate_set_is_returned_unchanged() -> None:
    results = await RerankingRetriever(FakeCandidates([]), ScriptedReranker()).retrieve(
        RetrievalRequest(query="q", as_of_round=9)
    )

    assert results == []


# ------------------------------------------------------------------- startup


async def test_reranking_can_be_switched_off() -> None:
    assert await build_reranker(Settings(rerank_enabled=False)) is None


async def test_a_model_that_will_not_load_degrades_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A machine with no network still retrieves, with the shortlist in the order
    the cheap stage produced — the same contract as the embedder."""

    def explode(model: str) -> None:
        raise RuntimeError("could not fetch the model")

    monkeypatch.setattr("fastembed.rerank.cross_encoder.TextCrossEncoder", explode, raising=False)

    assert await build_reranker(Settings(rerank_enabled=True)) is None
