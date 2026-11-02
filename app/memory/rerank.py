"""Cross-encoder reranking: re-read the query against each candidate.

Every scorer before this point compares *precomputed* representations. A dense
embedding is produced without knowing the query; a `ts_rank` counts term matches;
the composite score weights properties of the memory. A cross-encoder is the
first thing in the pipeline that actually reads the query and the candidate
together, which is why it can tell that "Beta Payroll said 900 INR is their
floor" answers "what are they charging now" while "Beta Payroll quoted 1,400 INR"
does not, even though both are about Beta's price.

It also cannot replace retrieval, and the reason is arithmetic: scoring one pair
takes about a millisecond, so ranking 50,000 memories per agent per round would
cost a minute of CPU per turn. A cross-encoder reorders a shortlist that a cheap
retriever produced. That is the whole division of labour — recall from the cheap
stage, precision from the expensive one — and it is why the roadmap lists
"reranking the top-5 instead of the top-30" as a pitfall: there is nothing to
reorder in five, and the memory that should win may be twentieth.

Three decisions:

* **`ms-marco-MiniLM-L-6-v2` through fastembed, not FlashRank.** It is the model
  FlashRank defaults to, and fastembed already provides it on the onnxruntime
  this project already depends on — so it arrives with no new dependency, the
  same lazy-load-and-fail-soft behaviour as the embedder, and the same absence of
  torch. 80 MB, downloaded once.

* **Scores are squashed, not used raw.** The model emits unbounded logits:
  measured +7.5 for a clear match and -11.4 for an unrelated memory. Those are
  fine for ordering and useless in a weighted sum, so `Retrieved.score` carries a
  sigmoid of the logit and the raw value is kept in `components` for anyone who
  wants it.

* **Cached by `(query, candidate ids)`, in process.** The pair is deterministic
  given the model, so the cache can never be stale — and a replayed round or a
  re-run of the probe suite asks the identical question. In-process rather than
  Postgres because a rerank costs 24 ms to recompute, which is not worth a round
  trip and a table; the asymmetry with 5.2's embedding cache is deliberate, since
  an embedding is shared across agents and rounds while a rerank is specific to
  one query over one shortlist.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from collections import OrderedDict
from collections.abc import Sequence
from typing import Any, Protocol

from app.core.config import Settings
from app.core.logging import get_logger

_log = get_logger("app.memory.rerank")

#: FlashRank's default model, 80 MB. The L-12 variant scores slightly better and
#: costs twice the latency; 6.4's budget is 120 ms p95 for the whole rerank and
#: L-6 spends 24 ms of it, so there is room to revisit this with a measurement.
DEFAULT_RERANK_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
#: How many (query, candidate) pairs to keep. Each entry is a handful of floats,
#: so this is kilobytes; the bound exists to stop a long-running process from
#: holding every query it has ever seen.
CACHE_ENTRIES = 2_048


class Reranker(Protocol):
    """Scores each candidate against the query, higher is better."""

    @property
    def model(self) -> str: ...

    async def scores(self, query: str, documents: Sequence[str]) -> list[float]: ...


def cache_key(model: str, query: str, documents: Sequence[str]) -> str:
    """A hash of everything the answer depends on.

    The documents are hashed in the order given, not sorted: reranking is a
    function of the shortlist *as presented*, and two different orders of the
    same candidates are the same question only because this model happens to be
    order-independent. Hashing the order costs nothing and avoids relying on that.
    """
    digest = hashlib.sha256(model.encode())
    digest.update(query.encode())
    for document in documents:
        digest.update(b"\x00")
        digest.update(document.encode())
    return digest.hexdigest()


class CrossEncoderReranker:
    """`ms-marco-MiniLM` behind the protocol, loaded on first use.

    Fails soft, like the embedder: a model that cannot be fetched makes
    `scores` return nothing, and the caller keeps the order it already had. A
    reranker is an improvement to a ranking that already works, so it must not be
    able to take the system down.
    """

    def __init__(
        self, model: str = DEFAULT_RERANK_MODEL, *, cache_entries: int = CACHE_ENTRIES
    ) -> None:
        self._model = model
        self._encoder: Any | None = None
        self._lock = asyncio.Lock()
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self._cache_entries = cache_entries
        self.hits = 0
        self.misses = 0

    @property
    def model(self) -> str:
        return self._model

    @property
    def loaded(self) -> bool:
        return self._encoder is not None

    async def scores(self, query: str, documents: Sequence[str]) -> list[float]:
        if not documents:
            return []
        key = cache_key(self._model, query, documents)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            self.hits += 1
            return list(cached)
        self.misses += 1
        encoder = await self._load()
        # onnxruntime is synchronous and CPU-bound; 24 ms on the event loop would
        # stall every other branch of a sixteen-agent round.
        values = await asyncio.to_thread(
            lambda: [float(s) for s in encoder.rerank(query, documents)]
        )
        self._cache[key] = values
        while len(self._cache) > self._cache_entries:
            self._cache.popitem(last=False)
        return list(values)

    async def warm(self) -> bool:
        """Load the model now rather than inside a round. Returns success."""
        try:
            await self.scores("warm", ["warm"])
        except Exception as exc:
            _log.warning(
                "rerank.unavailable", model=self._model, error=f"{type(exc).__name__}: {exc}"
            )
            return False
        return True

    async def _load(self) -> Any:
        async with self._lock:
            if self._encoder is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self._encoder = await asyncio.to_thread(TextCrossEncoder, self._model)
                _log.info("rerank.loaded", model=self._model)
            return self._encoder


def confidence(logit: float) -> float:
    """A cross-encoder logit on a [0, 1] scale.

    Measured range on this corpus is about -11 to +8, so a sigmoid saturates at
    both ends — which is the right behaviour for a *score* and the wrong one for
    a *difference*. Ordering always uses the raw logit; this is only for display
    and for any weighted combination, where an unbounded term would dominate
    every bounded one.
    """
    if logit >= 0:
        return 1.0 / (1.0 + math.exp(-logit))
    # Rearranged for numerical stability at large negative logits.
    exponential = math.exp(logit)
    return exponential / (1.0 + exponential)


async def build_reranker(settings: Settings) -> Reranker | None:
    """The configured reranker, or `None` if there is not one to be had.

    `None` for both "switched off" and "could not be loaded", because callers
    treat them identically: keep the order the cheap stage produced. The
    difference is in the log, where it belongs — the same contract as
    `build_embedder`, for the same reason.
    """
    if not settings.rerank_enabled:
        _log.info("rerank.disabled")
        return None
    reranker = CrossEncoderReranker(settings.rerank_model)
    if not await reranker.warm():
        return None
    return reranker
