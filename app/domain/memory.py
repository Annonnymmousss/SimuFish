"""What an agent remembers, and the shapes the memory layer stores.

In the domain because the memory layer creates these, the infrastructure layer
persists them, and the agents layer reads them — three callers, one vocabulary.

**Two clocks, and the distinction is the whole bi-temporal idea.** `valid_from`
and `valid_to` are *world* time, measured in rounds: when the remembered thing
was true of the simulation. `ingested_at` is *system* time: when we learned it.
A memory that stops being true in round 7 is not deleted, it is closed — so a
question asked of round 5 still sees it, and the belief revision Phase 7 builds
can say "this was believed then and is not now" instead of silently rewriting
history. In a simulated world the round *is* the world clock, which is why these
are integers rather than timestamps.

**Why not append-only.** A store that only grows makes an agent worse over twenty
rounds, not better: retrieval returns the same stale fact and its three
corrections with equal standing, and the agent acts on whichever the ranker
happened to favour. Hence `superseded_by`, `valid_to` and a dedupe key — the
write path reconciles (Phase 5.4) rather than accumulating.

**Scope is a type, not a convention.** `MemoryScope` exists so that "every query
is scoped to one agent in one run" can be enforced by a constructor rather than
remembered at each call site. Cross-agent leakage is the failure that invalidates
every result a simulation produces, and it is invisible when it happens.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: The four tiers a memory can belong to (PRD 7.1). `observation` is what an
#: agent saw, `reflection` is what it concluded, `belief` is what it holds to be
#: true, `semantic` is background knowledge that did not come from a round.
MemoryKind = Literal[
    "observation",
    "reflection",
    # A compression of a window of rounds, kept distinct from a reflection:
    # a reflection is a conclusion *drawn from* memories, a summary is those
    # memories compressed. Conflating them would make "insights per
    # reflection" count bookkeeping.
    "summary",
    "belief",
    "semantic",
]
#: How two memories relate. A tiny graph, not a general one: these three are what
#: reconciliation and belief revision need to explain themselves.
LinkKind = Literal["derived_from", "contradicts", "merged_into"]

#: Importance is a 1-10 integer because that is what the scorer returns (2.2) and
#: what the retrieval score consumes (PRD 7.3).
MIN_IMPORTANCE = 1
MAX_IMPORTANCE = 10
#: A memory is one or two sentences by construction — the write path compresses an
#: event into an observation rather than storing the event. The cap is here
#: because "unbounded text length" is a listed pitfall: an embedding model
#: truncates at 512 tokens anyway, so anything longer is stored and not retrieved.
MAX_MEMORY_CHARS = 2_000
#: Core memory is always in context, so its size is a context budget, not a
#: storage one. Letta's fixed-size block, with the number written down.
MAX_CORE_MEMORY_CHARS = 1_000

_WHITESPACE = re.compile(r"\s+")


class MemoryScope(BaseModel):
    """One agent in one run: the only namespace a memory query may address.

    Passed to a repository at construction so that scoping is structural. A
    method that took `run_id` and `agent_id` as arguments would be one typo away
    from reading another agent's memories, and nothing about the result would
    look wrong.
    """

    model_config = ConfigDict(frozen=True)

    run_id: UUID
    agent_id: str = Field(min_length=1, max_length=64)

    def __str__(self) -> str:
        return f"{self.run_id}/{self.agent_id}"


def normalise_text(text: str) -> str:
    """Case and whitespace folded, for comparing two memories' content.

    Only what is never meaningful: a memory written twice with different spacing
    is one memory, and one written in a different case is too.
    """
    return _WHITESPACE.sub(" ", text).strip().casefold()


def dedupe_key(agent_id: str, event_ids: tuple[str, ...], text: str) -> str:
    """Identity of a memory for the purpose of not writing it twice.

    `(agent, source events, normalised text)` — the triple that makes a replayed
    round idempotent. The round number is deliberately *not* in it: a replay
    re-runs the same round and must collide, and the same observation arriving
    again in a later round is a genuinely new memory because the events differ.
    """
    payload = "|".join([agent_id, *sorted(event_ids), normalise_text(text)])
    return hashlib.sha256(payload.encode()).hexdigest()[:48]


class Memory(BaseModel):
    """One thing an agent remembers.

    Frozen: a memory is revised by closing it and writing its successor, not by
    editing it, which is what makes the history answerable at a past round.
    """

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")

    id: UUID
    run_id: UUID
    agent_id: str = Field(min_length=1, max_length=64)
    kind: MemoryKind
    text: str = Field(min_length=1, max_length=MAX_MEMORY_CHARS)
    importance: int = Field(ge=MIN_IMPORTANCE, le=MAX_IMPORTANCE)
    #: The round this memory was written in.
    round: int = Field(ge=0)
    #: Which events it came from, so a report can cite them (PRD 10).
    source_event_ids: tuple[str, ...] = ()
    #: Where the content came from, beyond the event ids: the world item, the
    #: reflection that produced it, the document span. Shape varies by kind.
    provenance: dict[str, object] = Field(default_factory=dict)
    #: World time. `valid_to` of `None` means "still true as far as we know".
    valid_from: int = Field(ge=0)
    valid_to: int | None = Field(default=None, ge=0)
    #: System time: when we learned it, which is not when it became true.
    ingested_at: datetime | None = None
    #: The memory that replaced this one, when reconciliation decided to update.
    superseded_by: UUID | None = None
    #: Retrieval bookkeeping (PRD 7.3): recency of use and how often.
    access_count: int = Field(default=0, ge=0)
    last_accessed_round: int | None = Field(default=None, ge=0)
    #: Multiplier applied by forgetting (PRD 7.6). 1.0 is untouched.
    decay: float = Field(default=1.0, ge=0.0, le=1.0)
    embedding_model: str | None = Field(default=None, max_length=128)
    dedupe_key: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("a memory cannot stop being true before it started")
        if self.superseded_by == self.id:
            raise ValueError("a memory cannot supersede itself")
        return self

    @property
    def scope(self) -> MemoryScope:
        return MemoryScope(run_id=self.run_id, agent_id=self.agent_id)

    @property
    def open(self) -> bool:
        """Still true as far as the run knows."""
        return self.valid_to is None and self.superseded_by is None

    def was_valid_at(self, round_number: int) -> bool:
        """Whether this memory was true at a given round of world time.

        The question bi-temporality exists to answer: what did this agent believe
        *then*, asked after we have learned it was wrong.
        """
        if round_number < self.valid_from:
            return False
        return self.valid_to is None or round_number < self.valid_to


class MemoryLink(BaseModel):
    """An edge between two memories: how one came from, or contradicts, another."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    source_id: UUID
    target_id: UUID
    kind: LinkKind
    #: Why reconciliation drew it, kept so a surprising merge can be read back.
    reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _not_a_self_loop(self) -> Self:
        if self.source_id == self.target_id:
            raise ValueError("a memory cannot link to itself")
        return self


class Belief(BaseModel):
    """What an agent holds to be true, as a revisable triple (PRD 5.1).

    A triple rather than a sentence because revision needs to find the *same*
    belief again: "Beta Payroll / will_match / a price cut" is one belief whose
    confidence moves, and finding it by subject and predicate is what makes that
    an update instead of a second opinion.
    """

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")

    id: UUID
    run_id: UUID
    agent_id: str = Field(min_length=1, max_length=64)
    subject: str = Field(min_length=1, max_length=200)
    predicate: str = Field(min_length=1, max_length=120)
    object: str = Field(min_length=1, max_length=500)
    confidence: float = Field(ge=0.0, le=1.0)
    #: The memories this rests on, so a belief can be defended or withdrawn.
    evidence_memory_ids: tuple[UUID, ...] = ()
    updated_round: int = Field(ge=0)

    @property
    def scope(self) -> MemoryScope:
        return MemoryScope(run_id=self.run_id, agent_id=self.agent_id)


class CoreMemory(BaseModel):
    """The one block that is always in an agent's context.

    Bounded, and the bound is the point: this is a context budget rather than a
    storage one, so it is editable by the agent and capped by the schema. Letta's
    core tier, with the size written down instead of assumed.
    """

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")

    run_id: UUID
    agent_id: str = Field(min_length=1, max_length=64)
    block: str = Field(default="", max_length=MAX_CORE_MEMORY_CHARS)
    updated_round: int = Field(default=0, ge=0)

    @property
    def scope(self) -> MemoryScope:
        return MemoryScope(run_id=self.run_id, agent_id=self.agent_id)


@dataclass(frozen=True)
class FusedHit:
    """One result of a hybrid search, with the ranks that produced it.

    Lives here because both the repository that computes it and the memory layer
    that consumes it need the shape, and neither may import the other's module.

    The ranks are kept rather than thrown away once fused. Reciprocal rank fusion
    collapses two orderings into one number, and that number is meaningless on
    its own — 0.032 says nothing about whether a memory arrived because it reads
    like the query or because it contains a word from it. `vector_rank` and
    `keyword_rank` are what let the decision inspector answer "why did this
    surface", and what let an ablation attribute a win to the half that earned
    it. `None` means that half did not return this memory at all.
    """

    memory: Memory
    score: float
    vector_rank: int | None
    keyword_rank: int | None
