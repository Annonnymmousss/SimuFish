"""The composite retrieval score, and the diversity selection over it.

PRD §7.3 extends the Generative Agents formulation (recency · importance ·
relevance) with two terms a social world needs:

```
score(m | q, a, t) =
      w_rel · relevance(q, m)
    + w_rec · exp(-λ · (t - m.round))
    + w_imp · m.importance / 10
    + w_soc · affinity(a, actor_of(m))
    - w_red · redundancy(m, already selected)
```

6.1's baseline measured this to be where the gains are: cosine-only scored worst
on exactly the four probes these terms exist for — diversity (0.13), importance
over age (0.24), social affinity (0.41) and recency (0.65).

Three decisions are made here rather than inherited.

**λ is derived, not adopted.** The PRD suggests λ ≈ 0.25 per round, which is a
half-life of 2.8 rounds — sensible for Generative Agents, whose timesteps are
minutes of a simulated day, and far too aggressive for a 20-round negotiation,
where a round-2 memory would be at half weight by round 5.

The requirement that fixes it is the roadmap's: a round-1 memory with high
importance must still surface late in a run. That is a claim about the *relative*
size of two terms, so it can be solved rather than guessed at:

    the recency advantage of a fresh memory over one `g` rounds old
        is at most   w_rec · (1 - exp(-λ·g))
    the importance advantage of a 10 over a 5
        is           w_imp · 0.5

Requiring the second to strictly dominate gives `exp(-λ·g) > 1 - w_imp/(2·w_rec)`,
and with the PRD's `w_rec = w_imp = 0.20` that is `exp(-λ·g) > 0.5` — the recency
term must not have halved yet. So the half-life has to exceed the longest gap a
run can produce, which is the run itself: 20 rounds.

Setting it *to* the longest gap would be a tie rather than a win, which is how
this constant was wrong on the first attempt — 14 rounds made the two terms
exactly equal at g = 14. A test asserts the property for every gap in a run
rather than asserting the number, so changing the weights cannot quietly break
the behaviour the constant exists for.

**Redundancy is computed on embeddings, re-embedded from the cache.** The stored
vectors are not carried on the `Memory` value object — a 384-float field on a
domain model that most callers do not need — so MMR embeds the candidate texts
instead. 5.2's cache is keyed by content hash, so after the first round this is a
single batched lookup rather than a model call, and the vectors are the same ones
the store holds because they come from the same model.

**Every term is reported, not just the total.** `components` carries all five, so
the decision inspector can say *why* a memory surfaced and 6.7's ablation can
attribute a win to the term that earned it. A single number would make both
impossible.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.memory import MAX_IMPORTANCE, Memory
from app.memory.decay import applied

#: Rounds over which the recency term halves. The length of a run, so that the
#: recency term has not halved for *any* gap a run can produce — which is what
#: makes a high-importance early memory outrank a fresh mediocre one at every
#: round, not merely at the last one. See the derivation in the module docstring.
MAX_RUN_ROUNDS = 20.0
RECENCY_HALF_LIFE_ROUNDS = MAX_RUN_ROUNDS
#: λ in `exp(-λ · age)`. Derived, so changing the half-life changes this and the
#: calibration test re-checks the property rather than the number.
RECENCY_LAMBDA = math.log(2) / RECENCY_HALF_LIFE_ROUNDS

#: Affinity for a memory the agent authored itself. An agent trusts its own
#: observation of what it did more than its report of what somebody said.
SELF_AFFINITY = 1.0
#: Affinity when nothing is known about the source. Deliberately mid-scale: this
#: is a placeholder for Phase 9's trust graph, and a default of 1.0 would make
#: the whole term a constant that changes no ranking while looking active.
NEUTRAL_AFFINITY = 0.5

_WORD = re.compile(r"[a-z0-9][a-z0-9\-:,.]*")


class RetrievalWeights(BaseModel):
    """The five weights, validated, with PRD §7.3's defaults.

    Validated because these are exposed as UI sliders (PRD §7.3) and arrive from
    agent traits in Phase 9: a negative weight would invert a term silently, and
    an all-zero set would rank every memory identically while looking like a
    configuration rather than a bug.

    Deliberately **not** required to sum to 1. The additive terms are each in
    [0, 1] so the total is bounded by the sum of the weights, and nothing
    downstream compares scores across weight settings — 6.7's ablation compares
    *rankings*. Forcing normalisation would mean turning one term off silently
    reweighted the others, which would make an ablation uninterpretable.
    """

    model_config = ConfigDict(frozen=True)

    relevance: float = Field(default=0.35, ge=0.0, le=1.0)
    recency: float = Field(default=0.20, ge=0.0, le=1.0)
    importance: float = Field(default=0.20, ge=0.0, le=1.0)
    social: float = Field(default=0.15, ge=0.0, le=1.0)
    #: Subtracted, so a larger value means *more* diversity.
    redundancy: float = Field(default=0.10, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _something_must_rank(self) -> RetrievalWeights:
        if self.relevance + self.recency + self.importance + self.social == 0.0:
            raise ValueError(
                "every ranking weight is zero, so all memories would score alike; "
                "set at least one of relevance, recency, importance or social"
            )
        return self

    @property
    def names(self) -> tuple[str, ...]:
        return ("relevance", "recency", "importance", "social", "redundancy")


class AffinitySource(Protocol):
    """How much an agent weights a memory by where it came from.

    Phase 9 replaces this with `trust(a, actor) · graph_proximity`, fed from an
    agent's `herd_bias` trait. Until then the implementation below uses the one
    distinction the data already supports — did this agent see it itself, or is
    it reporting someone else — which is enough for the term to be active and
    measurable rather than a constant pretending to be a feature.
    """

    def affinity(self, viewer: str, memory: Memory) -> float: ...


class ProvenanceAffinity:
    """Affinity from `provenance.actor_id`, with an optional trust table.

    `trust` maps an actor id to a value in [0, 1] and is where Phase 9's graph
    will plug in. An actor absent from the table scores `NEUTRAL_AFFINITY`, and a
    memory of the agent's own action scores `SELF_AFFINITY` — an agent is a
    better source on its own actions than on anyone's words.
    """

    def __init__(self, trust: Mapping[str, float] | None = None) -> None:
        self._trust = dict(trust or {})

    def affinity(self, viewer: str, memory: Memory) -> float:
        actor = str(memory.provenance.get("actor_id") or "")
        if not actor:
            return NEUTRAL_AFFINITY
        if actor == viewer:
            return SELF_AFFINITY
        return self._trust.get(actor, NEUTRAL_AFFINITY)


def recency(memory: Memory, as_of_round: int, *, lam: float = RECENCY_LAMBDA) -> float:
    """`exp(-λ · age)`, clamped so a future memory cannot score above a fresh one.

    The clamp is defensive rather than expected: retrieval filters future rounds
    out before scoring, so an age below zero means the as-of predicate was
    bypassed. Scoring it as "very recent" would reward exactly the bug 6.2 fences
    against, so it is treated as age zero and the caller's own leak test catches
    the rest.
    """
    age = max(0, as_of_round - memory.round)
    return math.exp(-lam * age)


def importance(memory: Memory) -> float:
    return memory.importance / MAX_IMPORTANCE


def tokens(text: str) -> frozenset[str]:
    """Content words, for the textual half of redundancy.

    Kept because it is what catches a near-duplicate that an embedding scores as
    merely similar: "Beta offered 900 INR for two years" and "Beta put a two-year
    deal at 900 INR a seat" share almost every token and sit at a cosine distance
    that is small but not small enough to be obviously redundant.
    """
    return frozenset(_WORD.findall(text.lower()))


def jaccard(left: str, right: str) -> float:
    first, second = tokens(left), tokens(right)
    if not first or not second:
        return 0.0
    return len(first & second) / len(first | second)


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Unit vectors in, so this is a dot product. 5.2 guarantees the norm."""
    return sum(a * b for a, b in zip(left, right, strict=True))


@dataclass(frozen=True)
class Candidate:
    """A memory with everything the score needs, before weights are applied."""

    memory: Memory
    relevance: float
    vector: Sequence[float] | None = None


def term_scores(
    candidate: Candidate,
    *,
    viewer: str,
    as_of_round: int,
    affinity: AffinitySource,
    lam: float = RECENCY_LAMBDA,
    use_decay: bool = True,
) -> dict[str, float]:
    """The four additive terms, each in [0, 1]. Redundancy is added by selection.

    **Decay scales importance and nothing else.** Importance is the claim "this
    mattered to this actor", and a memory nothing has retrieved in ten rounds has
    had that claim quietly disconfirmed (7.6). Relevance and recency are facts
    about a memory that use cannot change — how well it matches a query, and when
    it was recorded — so decay has no business touching them. Adding a sixth
    weighted term instead would have meant re-tuning the five 6.3 measured.

    `use_decay=False` is what the ablation row runs, so "disable decay and show
    the degradation" is one argument rather than a second code path.
    """
    weighted_importance = importance(candidate.memory)
    if use_decay:
        weighted_importance = applied(weighted_importance, candidate.memory.decay)
    return {
        "relevance": max(0.0, min(1.0, candidate.relevance)),
        "recency": recency(candidate.memory, as_of_round, lam=lam),
        "importance": weighted_importance,
        "social": affinity.affinity(viewer, candidate.memory),
        "decay": candidate.memory.decay,
    }


def weighted(components: Mapping[str, float], weights: RetrievalWeights) -> float:
    return (
        weights.relevance * components.get("relevance", 0.0)
        + weights.recency * components.get("recency", 0.0)
        + weights.importance * components.get("importance", 0.0)
        + weights.social * components.get("social", 0.0)
        - weights.redundancy * components.get("redundancy", 0.0)
    )


def redundancy_against(candidate: Candidate, selected: Sequence[Candidate]) -> float:
    """How much of this memory is already covered by what has been chosen.

    The **maximum** similarity to any selected memory, not the mean: one
    near-duplicate already in the list is the whole objection to adding another,
    and averaging would let a memory that duplicates one result and differs from
    six look diverse.

    Embedding similarity and token overlap are combined by taking whichever is
    larger, because they fail differently. Two paraphrases with no shared
    vocabulary are caught by the embedding; two memories about the same fact in
    nearly the same words are caught by the tokens even when the embedding puts
    them at a distance that reads as merely related.
    """
    if not selected:
        return 0.0
    scores = []
    for other in selected:
        textual = jaccard(candidate.memory.text, other.memory.text)
        semantic = (
            cosine(candidate.vector, other.vector)
            if candidate.vector is not None and other.vector is not None
            else 0.0
        )
        scores.append(max(textual, semantic))
    return max(0.0, min(1.0, max(scores)))


def select_mmr(
    candidates: Sequence[Candidate],
    components: Mapping[str, dict[str, float]],
    weights: RetrievalWeights,
    *,
    limit: int,
) -> list[tuple[Candidate, float, dict[str, float]]]:
    """Greedy maximal-marginal-relevance selection over the composite score.

    Greedy rather than optimal: choosing the best diverse set of 8 from 30 is
    combinatorial, and the standard greedy pass — take the best, then repeatedly
    take whatever maximises `score - w_red · redundancy(already chosen)` — is what
    every implementation means by MMR. It is also the only version that can
    explain itself, since each pick has one reason.

    `components` is keyed by memory id so the per-term breakdown survives
    selection and reaches the inspector.
    """
    remaining = list(candidates)
    chosen: list[Candidate] = []
    results: list[tuple[Candidate, float, dict[str, float]]] = []

    while remaining and len(results) < limit:
        best: tuple[float, Candidate, dict[str, float]] | None = None
        for candidate in remaining:
            parts = dict(components[str(candidate.memory.id)])
            parts["redundancy"] = redundancy_against(candidate, chosen)
            score = weighted(parts, weights)
            if best is None or score > best[0]:
                best = (score, candidate, parts)
        assert best is not None
        score, candidate, parts = best
        remaining.remove(candidate)
        chosen.append(candidate)
        results.append((candidate, score, parts))
    return results
