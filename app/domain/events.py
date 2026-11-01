"""Events, and who is entitled to have seen one.

An event is what happened in the world; a memory is what one actor took away
from it. Keeping the two apart is what makes the write path auditable — a memory
cites the events it came from, and the audience rule below is the only thing
standing between a simulation and an agent that knows something it was never
told.

**Why the audience rule lives in `domain/` and is a pure function.** It is the
most security-like decision in the system and it fails silently: an agent acting
on a rival's private message is indistinguishable from an agent guessing well,
and no test of *behaviour* will catch it. So it is a total function of the event
and the roster, with no I/O, no model call and no configuration — which means it
can be exhausted by tests rather than sampled.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: Who an event is addressed to.
#:
#: * `public` — the whole roster sees it. The market noticing a price change.
#: * `private` — only the actor. Deciding something without announcing it.
#: * `dm` — the actor and the agents it named. A side deal.
Visibility = Literal["public", "private", "dm"]

#: What kind of thing happened. `action` is an agent's move; `world` is the
#: referee or the environment acting; `system` is a run-level occurrence an agent
#: may be told about (a rule change), kept distinct so it can be filtered out of
#: an agent's memory without filtering out the world.
EventType = Literal["action", "world", "system"]

MAX_SUMMARY_CHARS = 400


class Event(BaseModel):
    """One thing that happened, in a form the write path can consume.

    Frozen, because an event that can be edited after the fact is not a record.
    The `summary` is already a sentence: the referee that resolved the action
    wrote it, so the memory write path never has to ask a model to turn
    structured data back into prose.
    """

    model_config = ConfigDict(frozen=True)

    #: Derived from `(run, round, actor)` upstream, never random — a replayed
    #: round must produce the same id or every memory derived from it is new.
    id: str = Field(min_length=1, max_length=64)
    round: int = Field(ge=0)
    actor_id: str = Field(min_length=1, max_length=64)
    type: EventType = "action"
    visibility: Visibility = "public"
    #: Named recipients, for a `dm` and nothing else.
    recipients: tuple[str, ...] = ()
    #: One sentence, in the third person, naming its subjects explicitly.
    summary: str = Field(min_length=1, max_length=MAX_SUMMARY_CHARS)
    #: Structured detail, for the inspector. Never embedded.
    payload: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _recipients_match_visibility(self) -> Event:
        if self.visibility == "dm" and not self.recipients:
            raise ValueError("a dm with no recipients has no audience; use private")
        if self.visibility != "dm" and self.recipients:
            raise ValueError(f"recipients are only meaningful for a dm, not for {self.visibility}")
        if self.actor_id in self.recipients:
            raise ValueError("the actor is always in its own audience; do not name it")
        if len(set(self.recipients)) != len(self.recipients):
            raise ValueError("a recipient named twice would be an audience of duplicates")
        return self


def audience_for(event: Event, roster: Collection[str]) -> frozenset[str]:
    """Exactly which agents may remember this event.

    Intersected with the roster in every branch, not only for a dm: an event
    naming an agent that is not in this run must not conjure one, and a run
    forked with a smaller roster must not keep delivering to the agents it
    dropped.

    The actor is always included — an agent remembers what it itself did, which
    is what makes "I already tried lowering the price" possible.
    """
    present = frozenset(roster)
    actor = present & {event.actor_id}
    if event.visibility == "public":
        return present
    if event.visibility == "private":
        return actor
    return actor | (present & set(event.recipients))
