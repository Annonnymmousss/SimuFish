"""The write path: who saw what, how it was said, and what it replaced.

The expensive failures in this subsystem are all silent. An agent that remembers
a rival's private message still behaves plausibly; a round whose importance
scores are off by one position mislabels every memory after it; a replay that
writes duplicates leaves retrieval returning the same fact three times with
three different weights. None of those raise, so each one is a test here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from uuid import UUID, uuid4

import pytest
from app.domain.events import Event, audience_for
from app.domain.memory import LinkKind, Memory, MemoryScope
from app.memory.write import (
    MemoryWriter,
    Reconciler,
    Reconciliation,
    Scored,
    compress,
    observations_for,
)
from pydantic import ValidationError

RUN = uuid4()
ROSTER = {
    "buyer_1": "smb_buyer",
    "buyer_2": "smb_buyer",
    "seller_1": "incumbent",
    "regulator_1": "regulator",
}


def event(**overrides: object) -> Event:
    return Event.model_validate(
        {
            "id": "ev_1",
            "round": 3,
            "actor_id": "seller_1",
            "summary": "Beta Payroll cut its price to 1,100 INR per seat.",
            **overrides,
        }
    )


# ------------------------------------------------------------------ the audience


def test_a_public_event_is_remembered_by_everyone() -> None:
    assert audience_for(event(visibility="public"), ROSTER) == frozenset(ROSTER)


def test_a_private_event_is_remembered_only_by_its_actor() -> None:
    assert audience_for(event(visibility="private"), ROSTER) == {"seller_1"}


def test_a_dm_reaches_its_recipients_and_the_sender() -> None:
    """The sender is included without being named: an agent remembers what it
    said, which is what makes "I already offered them a discount" possible."""
    message = event(visibility="dm", recipients=("buyer_1",))

    assert audience_for(message, ROSTER) == {"seller_1", "buyer_1"}


def test_a_dm_to_someone_outside_the_run_does_not_conjure_them() -> None:
    """A fork with a smaller roster must stop delivering to the agents it dropped,
    and an event naming an agent this run never had must not create one."""
    message = event(visibility="dm", recipients=("buyer_1", "ghost_9"))

    assert audience_for(message, ROSTER) == {"seller_1", "buyer_1"}
    assert audience_for(message, {"buyer_1": "smb_buyer"}) == {"buyer_1"}, (
        "the actor is gone from this roster, so it is not in the audience either"
    )


def test_an_actor_outside_the_roster_gets_no_audience_at_all() -> None:
    assert audience_for(event(visibility="private"), {"buyer_1": "smb_buyer"}) == frozenset()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"visibility": "dm"}, "no recipients"),
        ({"visibility": "public", "recipients": ("buyer_1",)}, "only meaningful for a dm"),
        ({"visibility": "dm", "recipients": ("seller_1",)}, "always in its own audience"),
        ({"visibility": "dm", "recipients": ("buyer_1", "buyer_1")}, "named twice"),
    ],
    ids=["dm-with-nobody", "recipients-on-public", "actor-names-itself", "duplicate-recipient"],
)
def test_an_event_cannot_describe_an_incoherent_audience(
    overrides: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        event(**overrides)


# ----------------------------------------------------------------- compression


def test_the_actor_reads_its_own_action_in_the_first_person() -> None:
    """Not decoration: an agent that reads its own moves in the third person has
    no way to tell which of sixteen actors it is."""
    assert compress(event(), "seller_1").startswith("I did this:")
    assert compress(event(), "buyer_1").startswith("Beta Payroll")


def test_a_private_message_is_marked_as_one() -> None:
    message = event(visibility="dm", recipients=("buyer_1",))

    assert compress(message, "buyer_1").startswith("Privately:")


def test_entity_names_survive_compression_verbatim() -> None:
    """Phase 4 went to some trouble to make these names canonical; an observation
    saying "a competitor" could never be connected back to the entity."""
    assert "Beta Payroll" in compress(event(), "buyer_1")


def test_the_event_id_is_not_in_the_prose() -> None:
    """It belongs to provenance. Embedded, it would be treated as meaning."""
    assert "ev_1" not in compress(event(), "buyer_1")


def test_whitespace_is_folded_so_a_replay_produces_the_same_text() -> None:
    """The dedupe key hashes this text, so an unstable rendering would make a
    replayed round write duplicates."""
    assert compress(event(summary="Beta  cut\n its price."), "buyer_1") == "Beta cut its price."


def test_every_agent_gets_exactly_what_it_is_entitled_to() -> None:
    events = [
        event(id="ev_public", visibility="public"),
        event(id="ev_private", visibility="private"),
        event(id="ev_dm", visibility="dm", recipients=("buyer_1",)),
    ]

    per_agent = observations_for(events, ROSTER)

    assert {e.id for e, _ in per_agent["seller_1"]} == {"ev_public", "ev_private", "ev_dm"}
    assert {e.id for e, _ in per_agent["buyer_1"]} == {"ev_public", "ev_dm"}
    assert {e.id for e, _ in per_agent["buyer_2"]} == {"ev_public"}
    assert {e.id for e, _ in per_agent["regulator_1"]} == {"ev_public"}


# ----------------------------------------------------------------- the doubles


class FakeStore:
    """An in-memory `MemoryStore` for one agent, with the constraint that matters.

    `add` enforces the unique dedupe key the schema enforces, because the replay
    property depends on it and a double that accepted duplicates would make the
    replay test pass while the database refused.
    """

    def __init__(self, scope: MemoryScope, shared: dict[tuple[str, str], Memory]) -> None:
        self._scope = scope
        self._shared = shared
        self.links: list[tuple[UUID, UUID, LinkKind, str]] = []
        self.closed: list[tuple[UUID, int, UUID | None]] = []
        self.embedded: list[UUID] = []

    @property
    def scope(self) -> MemoryScope:
        return self._scope

    def _mine(self) -> list[Memory]:
        return [
            memory for (agent, _), memory in self._shared.items() if agent == self._scope.agent_id
        ]

    async def add(self, memories: Sequence[Memory]) -> list[Memory]:
        written = []
        for memory in memories:
            assert memory.scope == self._scope, "a store only ever writes its own agent"
            key = (memory.agent_id, memory.dedupe_key)
            if key in self._shared:
                continue
            self._shared[key] = memory
            written.append(memory)
        return written

    async def nearest(
        self, embedding: Sequence[float], *, limit: int = 10
    ) -> list[tuple[Memory, float]]:
        # Distance 0.1 for everything open: close enough that the writer always
        # consults the reconciler, which is what the tests want to exercise.
        return [(memory, 0.1) for memory in self._mine() if memory.open][:limit]

    async def close(self, memory_id: UUID, *, at_round: int, superseded_by: UUID | None) -> bool:
        for key, memory in self._shared.items():
            if memory.id == memory_id:
                self._shared[key] = memory.model_copy(
                    update={"valid_to": at_round, "superseded_by": superseded_by}
                )
                self.closed.append((memory_id, at_round, superseded_by))
                return True
        return False

    async def set_embeddings(self, vectors: Mapping[UUID, Sequence[float]], *, model: str) -> int:
        self.embedded.extend(vectors)
        return len(vectors)

    async def link(
        self, source_id: UUID, target_id: UUID, kind: LinkKind, *, reason: str = ""
    ) -> object | None:
        self.links.append((source_id, target_id, kind, reason))
        return None


class FakeEmbedder:
    model = "test-model"

    def __init__(self) -> None:
        self.batches: list[int] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.batches.append(len(texts))
        return [[float(len(text))] * 4 for text in texts]


class CountingScorer:
    """Records every call, so the per-archetype budget can be asserted."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    async def score(self, archetype: str, observations: Sequence[str]) -> list[Scored]:
        self.calls.append((archetype, tuple(observations)))
        return [Scored(score=7, reason=f"matters to {archetype}") for _ in observations]


class ScriptedReconciler:
    def __init__(self, *decisions: Reconciliation) -> None:
        self._decisions = list(decisions)
        self.seen: list[tuple[str, int]] = []

    async def decide(
        self, candidate: str, neighbours: Sequence[tuple[Memory, float]]
    ) -> Reconciliation:
        self.seen.append((candidate, len(neighbours)))
        if self._decisions:
            return self._decisions.pop(0)
        return Reconciliation(decision="ADD", reason="nothing comparable")


def build(
    reconciler: Reconciler | None = None, embedder: FakeEmbedder | None = None
) -> tuple[MemoryWriter, CountingScorer, dict[str, FakeStore], dict[tuple[str, str], Memory]]:
    shared: dict[tuple[str, str], Memory] = {}
    stores: dict[str, FakeStore] = {}
    scorer = CountingScorer()

    def store_for(scope: MemoryScope) -> FakeStore:
        return stores.setdefault(scope.agent_id, FakeStore(scope, shared))

    writer = MemoryWriter(
        store_for,
        embedder=embedder if embedder is not None else FakeEmbedder(),
        scorer=scorer,
        reconciler=reconciler,
    )
    return writer, scorer, stores, shared


# ------------------------------------------------------------------ the writer


async def test_importance_is_scored_once_per_archetype_not_once_per_agent() -> None:
    """Phase 5's exit criterion, as a test. Two SMB buyers seeing the same public
    event is one question, not two — and with 16 agents over 4 archetypes that
    is the difference between an affordable write path and an unaffordable one.
    """
    writer, scorer, _, _ = build()

    await writer.write_round(
        run_id=RUN,
        round_number=3,
        events=[event(visibility="public"), event(id="ev_2", summary="A regulator opened a case.")],
        roster=ROSTER,
    )

    assert len(scorer.calls) == 3, "one call per archetype present, regardless of agent count"
    assert sorted(archetype for archetype, _ in scorer.calls) == [
        "incumbent",
        "regulator",
        "smb_buyer",
    ]


def test_the_same_sentence_is_scored_once_even_across_agents() -> None:
    """Two buyers see the identical public event, so the archetype's batch holds
    one copy of that sentence rather than two."""
    events = [event(visibility="public")]
    per_agent = observations_for(events, ROSTER)

    buyer_sentences = {sentence for _, sentence in per_agent["buyer_1"]}
    assert buyer_sentences == {sentence for _, sentence in per_agent["buyer_2"]}


async def test_a_round_written_twice_creates_no_duplicates() -> None:
    """The replay-safety criterion. The dedupe key excludes the round precisely
    so that re-running the same round collides with itself."""
    writer, _, _, shared = build()
    events = [event(visibility="public"), event(id="ev_2", visibility="private")]

    first = await writer.write_round(run_id=RUN, round_number=3, events=events, roster=ROSTER)
    second = await writer.write_round(run_id=RUN, round_number=3, events=events, roster=ROSTER)

    assert first.written == 5, "four agents see the public event, the actor also sees its own"
    assert second.written == 0
    assert second.skipped_duplicate == 5
    assert len(shared) == 5


async def test_an_agent_holding_nothing_is_not_asked_to_reconcile() -> None:
    """Round one has no neighbours, so there is nothing a model could decide.
    Asking anyway would be one call per observation per agent for an answer the
    empty store already gave.
    """
    reconciler = ScriptedReconciler()
    writer, _, _, _ = build(reconciler=reconciler)

    result = await writer.write_round(
        run_id=RUN, round_number=3, events=[event(visibility="public")], roster=ROSTER
    )

    assert reconciler.seen == []
    assert result.decisions == {"ADD": 4}
    assert result.written == 4


async def test_a_noop_stores_nothing() -> None:
    """Which can only happen once something is held — so the agent is given a
    memory first, then shown the same thing again."""
    writer, _, _, shared = build(reconciler=ScriptedReconciler())
    await writer.write_round(
        run_id=RUN, round_number=3, events=[event(visibility="public")], roster=ROSTER
    )
    held = len(shared)

    writer._reconciler = ScriptedReconciler(
        *[Reconciliation(decision="NOOP", reason="already known") for _ in range(8)]
    )
    result = await writer.write_round(
        run_id=RUN,
        round_number=4,
        events=[event(id="ev_2", visibility="public", summary="Beta Payroll cut its price.")],
        roster=ROSTER,
    )

    assert result.written == 0
    assert result.decisions == {"NOOP": 4}
    assert len(shared) == held, "nothing new was stored"


async def test_an_update_closes_the_memory_it_replaces_and_records_why() -> None:
    writer, _, stores, _ = build(reconciler=ScriptedReconciler())
    await writer.write_round(
        run_id=RUN, round_number=3, events=[event(visibility="private")], roster=ROSTER
    )
    [held] = stores["seller_1"]._mine()

    writer._reconciler = ScriptedReconciler(
        Reconciliation(decision="UPDATE", reason="the price moved to 900", target_id=held.id)
    )
    result = await writer.write_round(
        run_id=RUN,
        round_number=4,
        events=[event(id="ev_2", visibility="private", summary="Beta cut its price to 900 INR.")],
        roster=ROSTER,
    )

    store = stores["seller_1"]
    assert result.superseded == 1
    assert store.closed[0][0] == held.id
    assert store.closed[0][1] == 4, "closed in the round that replaced it, not deleted"
    assert store.links[0][2] == "merged_into"
    assert "price moved" in store.links[0][3]


async def test_a_delete_is_recorded_as_a_contradiction_not_a_merge() -> None:
    """Both close the old row; the difference is what the link and the reason say
    happened — the world changed, or the agent had been wrong."""
    writer, _, stores, _ = build(reconciler=ScriptedReconciler())
    await writer.write_round(
        run_id=RUN, round_number=3, events=[event(visibility="private")], roster=ROSTER
    )
    [held] = stores["seller_1"]._mine()

    writer._reconciler = ScriptedReconciler(
        Reconciliation(decision="DELETE", reason="that price was never offered", target_id=held.id)
    )
    await writer.write_round(
        run_id=RUN,
        round_number=4,
        events=[event(id="ev_2", visibility="private", summary="No discount was ever offered.")],
        roster=ROSTER,
    )

    assert stores["seller_1"].links[0][2] == "contradicts"


async def test_replaying_a_supersession_does_not_move_the_closing_round() -> None:
    """A duplicate means this round already ran, so its closure was already
    applied. Applying it again would push `valid_to` into a round in which the
    memory was no longer being replaced, and the past would stop being
    answerable at the round where it actually changed.
    """
    writer, _, stores, _ = build(reconciler=ScriptedReconciler())
    await writer.write_round(
        run_id=RUN, round_number=3, events=[event(visibility="private")], roster=ROSTER
    )
    [held] = stores["seller_1"]._mine()
    replacement = [event(id="ev_2", visibility="private", summary="Beta cut its price to 900 INR.")]

    for _ in range(2):
        writer._reconciler = ScriptedReconciler(
            Reconciliation(decision="UPDATE", reason="the price moved", target_id=held.id)
        )
        await writer.write_round(run_id=RUN, round_number=4, events=replacement, roster=ROSTER)

    assert len(stores["seller_1"].closed) == 1, "closed once, by the round that did it"


async def test_without_an_embedder_observations_are_stored_unreconciled() -> None:
    """A machine with no model cached still runs a simulation; its memory is
    noisier, which `/readyz` already reports as degraded."""
    shared: dict[tuple[str, str], Memory] = {}
    stores: dict[str, FakeStore] = {}
    reconciler = ScriptedReconciler()
    writer = MemoryWriter(
        lambda scope: stores.setdefault(scope.agent_id, FakeStore(scope, shared)),
        embedder=None,
        scorer=CountingScorer(),
        reconciler=reconciler,
    )

    result = await writer.write_round(
        run_id=RUN, round_number=3, events=[event(visibility="public")], roster=ROSTER
    )

    assert result.written == 4
    assert reconciler.seen == [], "no vectors, so nothing to find neighbours with"
    assert result.decisions == {"ADD": 4}


async def test_an_agent_only_ever_writes_its_own_memories() -> None:
    """Asserted inside the double, which refuses a memory built for another
    scope — the same refusal the repository makes."""
    writer, _, stores, _ = build()

    await writer.write_round(
        run_id=RUN, round_number=3, events=[event(visibility="public")], roster=ROSTER
    )

    for agent_id, store in stores.items():
        assert all(memory.agent_id == agent_id for memory in store._mine())


async def test_an_agents_memories_are_embedded_in_one_batch() -> None:
    """5.2 measured 165 texts a second at batch one against 383 at batch
    thirty-two, so one call per memory would be the slow way to do this."""
    embedder = FakeEmbedder()
    writer, _, _, _ = build(embedder=embedder)
    events = [event(id=f"ev_{index}", visibility="public") for index in range(3)]

    await writer.write_round(run_id=RUN, round_number=3, events=events, roster=ROSTER)

    assert 3 in embedder.batches, "three memories per agent, embedded together"


async def test_nothing_happens_when_there_is_nothing_to_write() -> None:
    writer, scorer, _, _ = build()

    assert (
        await writer.write_round(run_id=RUN, round_number=1, events=[], roster=ROSTER)
    ).written == 0
    assert (
        await writer.write_round(run_id=RUN, round_number=1, events=[event()], roster={})
    ).written == 0
    assert scorer.calls == []
