"""Packing retrieved memories into a context an agent can cite.

Retrieval produces a ranked list; a prompt needs a bounded block of text. The
conversion is where three things have to be decided, and all three have failure
modes that are invisible in the output:

* **The budget is hard.** PRD §7.3 caps retrieved context at ~900 tokens, and the
  reason is not politeness: a round is sixteen agents, so context that creeps is
  sixteen times the creep, and the free-tier token-per-minute ceilings in Phase 1
  are what a run dies against. `pack` therefore returns a block whose measured
  size is at or under the budget, and a test asserts it over every combination
  the fixture can produce rather than trusting the arithmetic.

* **Items are whole or absent.** A memory truncated mid-sentence is worse than a
  memory omitted: the agent reads "Beta Payroll lowered its quote to 1," and acts
  on a price that was never offered. So the packer drops, and says what it
  dropped.

* **Every item carries a citable tag.** `[m:3f8a21c4]` is how an agent's reasoning
  points back at the memory that produced it, which is what makes the decision
  inspector possible and what `PendingAction.cites` records. A full UUID would
  cost about nine tokens an item — seventy of the nine hundred for eight memories
  — so the tag is an eight-character prefix, with collisions resolved by
  lengthening rather than by hoping.

**Token counting uses the project's one definition.** `approx_tokens` lives in the
LLM layer and is what the ledger bills against; a packer with its own estimator
would report a budget that the thing charging for it disagreed with. It is an
estimate — characters over a constant — so the budget is converted to characters
*with the same constant* and enforced there. That makes "never exceeds the
budget" exactly true with respect to how this project counts, and approximately
true with respect to any real tokeniser, which is the honest version of the claim.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from app.domain.memory import CoreMemory, Memory
from app.llm.base import approx_tokens

#: PRD §7.3's cap on retrieved context per turn.
DEFAULT_BUDGET_TOKENS = 900
#: How many hex characters of a memory's id make a tag. Eight gives four billion
#: values against the eight to thirty items in one context; collisions are still
#: checked, because "unlikely" is not "impossible" and the failure would be an
#: agent citing the wrong memory.
TAG_LENGTH = 8
_TAG = re.compile(rf"\[m:([0-9a-f]{{{TAG_LENGTH},32}})\]")
#: Separator between packed items. Counted, because two newlines times thirty
#: items is real.
_JOIN = "\n"


@dataclass(frozen=True)
class PackedItem:
    """One memory as it appears in the prompt."""

    tag: str
    memory: Memory
    line: str

    @property
    def tokens(self) -> int:
        return approx_tokens(self.line)


@dataclass(frozen=True)
class PackedContext:
    """The block, and an account of what it cost and what it left out."""

    text: str
    items: tuple[PackedItem, ...] = ()
    #: Memories that did not fit, in the order they were dropped — which is
    #: lowest-scoring first, so this reads as "what the budget cost us".
    dropped: tuple[UUID, ...] = ()
    core_chars: int = 0
    notes: dict[str, str] = field(default_factory=dict)

    @property
    def tokens(self) -> int:
        return approx_tokens(self.text)

    @property
    def by_tag(self) -> dict[str, Memory]:
        return {item.tag: item.memory for item in self.items}


def _chars_for(tokens: int) -> int:
    """The budget in characters, using the same constant `approx_tokens` does.

    Derived rather than hard-coded: if the estimator's constant changes, this
    follows it, and the budget assertion keeps meaning the same thing.
    """
    probe = 10_000
    chars_per_token = probe // approx_tokens(probe)
    return tokens * chars_per_token


def tag_for(memory: Memory, taken: set[str]) -> str:
    """A short, unique handle for one memory within one context.

    Lengthened on collision rather than suffixed: a longer prefix of the same id
    is still a prefix of that id, so a tag always resolves by `startswith` and
    the inspector needs no separate mapping table.
    """
    hex_id = memory.id.hex
    for length in range(TAG_LENGTH, len(hex_id) + 1):
        candidate = hex_id[:length]
        if candidate not in taken:
            taken.add(candidate)
            return candidate
    # Two identical ids in one context, which is a caller bug rather than a
    # collision; dedup below removes it before this can happen.
    raise ValueError(f"memory {memory.id} appears twice in one context")


def render(memory: Memory, tag: str) -> str:
    """One memory as one line.

    The round is included because an agent reasoning about a sequence of events
    needs to know the order, and importance is not: it is a retrieval signal, and
    showing it invites the model to argue with the scorer instead of using the
    memory. The tag goes first so a model copying a prefix of the line still
    copies something citable.
    """
    return f"[m:{tag}] (round {memory.round}) {memory.text}"


def normalise(text: str) -> str:
    return " ".join(text.split()).casefold()


def pack(
    memories: Sequence[Memory],
    *,
    core: CoreMemory | None = None,
    budget_tokens: int = DEFAULT_BUDGET_TOKENS,
    preserve_sources: bool = False,
) -> PackedContext:
    """Pack ranked memories into the budget, highest-ranked first.

    With `preserve_sources`, equal text from distinct known source actors remains
    independently citable. Copies from one/unknown actor or the same source-event
    set still collapse. This follows declared provenance, not a guarantee of
    real-world source independence. The ordinary text-only mode remains available
    for other consumers and the frozen baseline comparison.

    `memories` must already be in the order retrieval chose; this does not
    re-rank, because a packer that re-ordered would silently undo whichever of
    6.2 through 6.5's stages produced the order.

    The core block is prepended unconditionally — it is the agent's standing
    self-description, and an agent that forgets who it is behaves worse than one
    that forgets a price. It is bounded at 1,000 characters by the schema (5.1),
    so it cannot exhaust a 900-token budget; a budget small enough for it to do so
    is a configuration error and raises rather than silently dropping it.

    Overflow drops rather than truncating, and keeps going: an item that does not
    fit is skipped and the next one is tried. The alternative — stopping at the
    first item that does not fit — leaves budget unused for no benefit, and the
    ordering guarantee people actually rely on is "nothing better was dropped in
    favour of something worse", which skipping preserves.
    """
    limit = _chars_for(budget_tokens)
    header = core.block.strip() if core and core.block.strip() else ""
    if len(header) > limit:
        raise ValueError(
            f"the core memory block is {len(header)} characters and the budget is "
            f"{limit}; a budget smaller than the core block cannot be honoured"
        )

    used = len(header)
    items: list[PackedItem] = []
    dropped: list[UUID] = []
    taken: set[str] = set()
    seen_text: set[tuple[str, str]] = set()
    seen_events: set[tuple[str, tuple[str, ...]]] = set()
    repeated = Counter(normalise(memory.text) for memory in memories)
    seen_ids: set[UUID] = set()

    for memory in memories:
        # Remove copies before budgeting. Source-aware consumers retain distinct
        # known actors, while copies of the same source event still collapse.
        text_key = normalise(memory.text)
        raw_actor = memory.provenance.get("actor_id")
        actor = raw_actor if isinstance(raw_actor, str) and 0 < len(raw_actor) <= 64 else ""
        key = (text_key, actor if preserve_sources else "")
        event_key = (text_key, tuple(sorted(memory.source_event_ids)))
        same_event = preserve_sources and bool(memory.source_event_ids) and event_key in seen_events
        if memory.id in seen_ids or key in seen_text or same_event:
            dropped.append(memory.id)
            continue
        tag = tag_for(memory, taken)
        line = render(memory, tag)
        if preserve_sources and repeated[text_key] > 1:
            # Actor ids are metadata, escaped as data rather than new instructions.
            source = json.dumps(actor or "unknown")
            line = f"[m:{tag}] (round {memory.round}; source {source}) {memory.text}"
        cost = len(line) + (len(_JOIN) if items or header else 0)
        if used + cost > limit:
            taken.discard(tag)
            dropped.append(memory.id)
            continue
        used += cost
        seen_ids.add(memory.id)
        seen_text.add(key)
        seen_events.add(event_key)
        items.append(PackedItem(tag=tag, memory=memory, line=line))

    body = _JOIN.join(item.line for item in items)
    text = _JOIN.join(part for part in (header, body) if part)
    return PackedContext(
        text=text,
        items=tuple(items),
        dropped=tuple(dropped),
        core_chars=len(header),
        notes={"budget_chars": str(limit), "used_chars": str(len(text))},
    )


def parse_citations(text: str, context: PackedContext) -> list[UUID]:
    """Resolve `[m:...]` tags in a model's output back to memory ids.

    Unknown tags are ignored rather than raising: a model that invents a citation
    has done something worth recording, and the place to record it is the
    decision inspector showing a claim with nothing behind it — not an exception
    that loses the whole turn. `uncited` in the graph state already tracks that.

    A tag resolves by prefix, which is why collisions lengthen rather than
    suffix: a model that copies more or fewer characters than the tag had still
    points at the same memory.
    """
    found: list[UUID] = []
    by_tag = context.by_tag
    for raw in _TAG.findall(text):
        exact = by_tag.get(raw)
        if exact is not None:
            if exact.id not in found:
                found.append(exact.id)
            continue
        matches = [
            memory for tag, memory in by_tag.items() if tag.startswith(raw) or raw.startswith(tag)
        ]
        if len(matches) == 1 and matches[0].id not in found:
            found.append(matches[0].id)
    return found
