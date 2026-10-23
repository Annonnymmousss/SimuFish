"""Entity resolution: what gets folded, what refuses to, and what is recorded.

The tests that matter here are the ones about *not* merging. A missed merge leaves
two rows a reviewer can see and join; an over-eager merge deletes an entity nobody
was looking at, and the first anyone knows of it is a simulation where a competitor
never acts. So the fake embedder below is scored from real measurements rather than
from convenient numbers — see the table in `docs/notes/04-*`.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import pytest
from app.agents.resolution import DEFAULT_THRESHOLD, resolve
from app.domain.world import Entity, names_may_be_one_entity, tokens

#: Cosines measured with `BAAI/bge-small-en-v1.5` on the real names. Pairs are
#: keyed unordered; anything unlisted scores low, which is the safe default for a
#: test about over-merging.
MEASURED: dict[frozenset[str], float] = {
    frozenset({"Beta Payroll", "Beta Payroll Services"}): 0.970,
    frozenset({"word of mouth", "Word of mouth channel"}): 0.906,
    frozenset({"Indian SMB market", "Indian SMBs"}): 0.890,
    frozenset({"Acme HR", "Acme Payroll"}): 0.870,
    frozenset({"Finch HR", "Finch"}): 0.861,
    frozenset({"Indian SMB market", "Indian enterprise market"}): 0.832,
    frozenset({"labour ministry", "finance ministry"}): 0.779,
    frozenset({"labour ministry", "Labour ministry payroll data regulation"}): 0.773,
    frozenset({"payroll", "Acme payroll"}): 0.806,
    frozenset({"ministry", "labour ministry"}): 0.773,
    frozenset({"market", "Indian SMB market"}): 0.720,
    frozenset({"HR", "Acme HR"}): 0.700,
    frozenset({"Acme HR", "Beta Payroll"}): 0.602,
}


class PairEmbedder:
    """Answers with the measured cosine for a pair of names.

    Exact for two names and only for two: it anchors on the first and places the
    second on the unit circle at the angle that reproduces the table. Reproducing
    a whole matrix of measured cosines in two dimensions is not possible, so the
    tests that need three names use `AlwaysSimilar` and are about grouping rather
    than about scores.
    """

    model = "measured"
    dimensions = 2

    def __init__(self) -> None:
        self.calls = 0
        self.embedded: list[str] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        self.embedded += list(texts)
        if not texts:
            return []
        anchor, *rest = texts
        vectors = [[1.0, 0.0]]
        for name in rest:
            score = MEASURED.get(frozenset({anchor, name}), 0.30)
            angle = math.acos(max(-1.0, min(1.0, score)))
            vectors.append([math.cos(angle), math.sin(angle)])
        return vectors


class AlwaysSimilar(PairEmbedder):
    """Everything it is asked about scores 1.0.

    For the tests about *grouping* — transitivity, ordering — where the scoring is
    not the subject and a measured table would only get in the way.
    """

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        self.embedded += list(texts)
        return [[1.0, 0.0] for _ in texts]


def entity(name: str, *, kind: str = "company", confidence: float = 0.9, **extra: Any) -> Entity:
    return Entity.model_validate(
        {
            "name": name,
            "type": kind,
            "summary": f"{name} takes part in this market.",
            "confidence": confidence,
            "evidence": f"a mention of {name}",
            **extra,
        }
    )


def span(doc: str = "scenario", chunk: int = 0, start: int = 0, end: int = 10) -> dict[str, Any]:
    return {"doc": doc, "chunk": chunk, "start": start, "end": end}


# ------------------------------------------------------- stage one: normalisation


async def test_the_deliberate_duplicate_fixture_resolves_to_one_node() -> None:
    """The roadmap's fixture, and Phase 4's exit criterion: three spellings, one
    entity, three names kept."""
    resolution = await resolve(
        [
            entity("Acme Inc.", confidence=0.70),
            entity("ACME", confidence=0.95),
            entity("Acme Corporation", confidence=0.80),
        ]
    )

    [acme] = resolution.entities
    assert acme.name == "ACME", "the most confident spelling survives"
    assert set(acme.aliases) == {"Acme Inc.", "Acme Corporation"}
    [record] = resolution.merges
    assert record.rule == "normalised"
    assert record.similarity is None, "identical strings; a score would be noise"
    assert set(record.folded_names) == {"Acme Inc.", "Acme Corporation"}


async def test_normalisation_needs_no_embedder() -> None:
    """The exact fold is free and runs unconditionally, so a machine with no model
    still builds a world — it just leaves the near-duplicates for the reviewer."""
    resolution = await resolve([entity("Acme Inc."), entity("ACME")], embedder=None)

    assert len(resolution.entities) == 1
    assert resolution.merges[0].rule == "normalised"


async def test_a_merge_keeps_every_alias_and_every_citation() -> None:
    """Two mentions of one company are two pieces of evidence for it."""
    resolution = await resolve(
        [
            entity("Acme Inc.", confidence=0.7, aliases=("Acme Ltd",), provenance=(span(),)),
            entity("ACME", confidence=0.95, provenance=(span("doc_1", 0, 5, 9),)),
        ]
    )

    [acme] = resolution.entities
    assert set(acme.aliases) == {"Acme Inc.", "Acme Ltd"}
    assert len(acme.provenance) == 2
    assert {where.doc for where in acme.provenance} == {"scenario", "doc_1"}


async def test_a_merge_record_holds_enough_to_undo_it() -> None:
    """ "Reversible" is the requirement: restoring a folded entity means putting
    back its type, summary, confidence and citations, none of which the survivor
    keeps."""
    folded = entity("Acme Inc.", confidence=0.7, provenance=(span(),))
    resolution = await resolve([folded, entity("ACME", confidence=0.95)])

    [record] = resolution.merges
    assert record.folded == (folded,), "the whole entity, not just its name"
    assert record.folded[0].provenance == folded.provenance


# ------------------------------------------------------------ the embedding stage


async def test_the_live_finding_now_folds() -> None:
    """What this subphase exists for. A live build produced "Indian SMB market"
    and "Indian SMBs" for one thing, and normalisation cannot fold them."""
    resolution = await resolve(
        [
            entity("Indian SMB market", kind="market", confidence=0.95),
            entity("Indian SMBs", kind="market", confidence=0.90),
        ],
        embedder=PairEmbedder(),
    )

    [market] = resolution.entities
    assert market.name == "Indian SMB market"
    assert market.aliases == ("Indian SMBs",)
    [record] = resolution.merges
    assert record.rule == "embedded"
    assert record.similarity == pytest.approx(0.890, abs=0.001)


@pytest.mark.parametrize(
    ("left", "right", "kind"),
    [
        ("Beta Payroll", "Beta Payroll Services", "company"),
        ("word of mouth", "Word of mouth channel", "channel"),
        ("labour ministry", "Labour ministry payroll data regulation", "regulation"),
        ("Finch HR", "Finch", "company"),
    ],
    ids=["suffix", "qualifier", "long-form", "short-form"],
)
async def test_a_longer_name_that_adds_detail_folds_into_the_shorter_one(
    left: str, right: str, kind: str
) -> None:
    resolution = await resolve(
        [entity(left, kind=kind, confidence=0.95), entity(right, kind=kind, confidence=0.80)],
        embedder=PairEmbedder(),
    )

    assert len(resolution.entities) == 1, f"{left!r} and {right!r} are one entity"
    assert resolution.merges[0].rule == "embedded"


# -------------------------------------------------------------- refusing to merge


@pytest.mark.parametrize(
    ("left", "right", "kind", "why"),
    [
        ("labour ministry", "finance ministry", "regulation", "one word differs, and it matters"),
        (
            "Acme HR",
            "Acme Payroll",
            "company",
            "a shared brand is not a shared entity, and 'HR' is the whole difference",
        ),
        ("Indian SMB market", "Indian enterprise market", "market", "different segments"),
        ("Acme HR", "Beta Payroll", "company", "unrelated"),
    ],
    ids=["ministries", "brand", "segments", "unrelated"],
)
async def test_two_different_entities_are_never_merged(
    left: str, right: str, kind: str, why: str
) -> None:
    """The failure mode worth guarding: over-merging deletes an entity nobody was
    looking at, and the first anyone knows is a competitor that never acts."""
    resolution = await resolve(
        [entity(left, kind=kind), entity(right, kind=kind)], embedder=PairEmbedder()
    )

    assert len(resolution.entities) == 2, why
    assert resolution.merges == []


async def test_the_ministries_case_is_why_a_threshold_cannot_stand_alone() -> None:
    """Measured: "labour ministry" against "finance ministry" scores **0.779**,
    *above* a genuine duplicate pair at 0.773. No threshold separates them, so the
    containment guard is what refuses the first and the threshold is what confirms
    the second."""
    assert MEASURED[frozenset({"labour ministry", "finance ministry"})] > DEFAULT_THRESHOLD
    assert not names_may_be_one_entity("labour ministry", "finance ministry")
    assert names_may_be_one_entity("labour ministry", "Labour ministry payroll data regulation")


async def test_containment_without_similarity_is_not_enough_either() -> None:
    """The other direction, and why both tests are needed: a generic word sits
    inside a specific name without being it. "market" is contained in "Indian SMB
    market", which the guards cannot tell apart from a real abbreviation, and the
    embedding can — measured at 0.720, below the threshold."""
    assert names_may_be_one_entity("market", "Indian SMB market"), "the guard allows it"

    resolution = await resolve(
        [
            entity("Indian SMB market", kind="market", confidence=0.95),
            entity("market", kind="market", confidence=0.5),
        ],
        embedder=PairEmbedder(),
    )

    assert len(resolution.entities) == 2, "and the embedding refuses it"
    assert resolution.rejected == [("Indian SMB market", "market", pytest.approx(0.720, abs=0.001))]


async def test_a_name_with_no_comparable_word_is_never_a_candidate() -> None:
    """A known limit of blocking, written down because its failure is silent.
    "HR" has no word long enough to block on, so it lands in no block and can
    never be compared — whatever an embedding would have said about it."""
    embedder = PairEmbedder()
    resolution = await resolve(
        [entity("Acme HR", confidence=0.95), entity("HR", confidence=0.6)], embedder=embedder
    )

    assert len(resolution.entities) == 2
    assert embedder.calls == 0, "not refused — never considered"


async def test_entities_of_different_types_are_never_compared() -> None:
    """A company and its product can share a name; merging them loses one."""
    embedder = PairEmbedder()
    resolution = await resolve(
        [entity("Acme HR", kind="company"), entity("Acme HR", kind="product")],
        embedder=embedder,
    )

    assert len(resolution.entities) == 2
    assert embedder.calls == 0, "the type guard settled it before the costly step"


async def test_a_refused_pair_is_reported_with_its_score() -> None:
    """ "What did it nearly merge" is the question asked of a resolution step that
    got something wrong. Only pairs that reached the embedder are reported: the
    ones the cheap guards turned down are numerous and uninteresting."""
    resolution = await resolve(
        [
            entity("Indian SMB market", kind="market", confidence=0.95),
            entity("market", kind="market", confidence=0.5),
        ],
        embedder=PairEmbedder(),
    )

    [(left, right, score)] = resolution.rejected
    assert {left, right} == {"Indian SMB market", "market"}
    assert score == pytest.approx(0.720, abs=0.001)


async def test_the_threshold_is_what_decides_a_borderline_pair() -> None:
    """The knob the 4.6 ablation will vary, behaving as a knob should. "Finch HR"
    and "Finch" pass the guards and measure 0.861, so they fall on either side of
    a threshold set above or below that."""
    pair = [entity("Finch HR", confidence=0.95), entity("Finch", confidence=0.8)]

    strict = await resolve(pair, embedder=PairEmbedder(), threshold=0.90)
    loose = await resolve(pair, embedder=PairEmbedder(), threshold=0.80)

    assert len(strict.entities) == 2
    assert len(loose.entities) == 1, "0.861 is above 0.80 and below 0.90"


# ------------------------------------------------------------------ the mechanics


async def test_blocking_only_compares_names_that_share_a_word() -> None:
    """What keeps this from being quadratic, and the reason a loose block key was
    chosen: a pair in no common block is never compared and nothing reports it."""
    embedder = PairEmbedder()
    await resolve(
        [entity("Acme HR"), entity("Beta Payroll"), entity("Gamma Systems")],
        embedder=embedder,
    )

    assert embedder.calls == 0, "three names, no shared word, nothing to compare"


async def test_merging_is_transitive() -> None:
    """A folds into B and B into C, so all three are one entity. Pairwise folding
    would make the answer depend on the order the pairs came in."""
    resolution = await resolve(
        [
            entity("Beta Payroll", confidence=0.95),
            entity("Beta Payroll Services", confidence=0.80),
            entity("Beta Payroll Services Private Limited", confidence=0.70),
        ],
        embedder=AlwaysSimilar(),
    )

    assert len(resolution.entities) == 1
    assert resolution.folded == 2


async def test_a_single_entity_needs_no_resolution_at_all() -> None:
    embedder = PairEmbedder()
    resolution = await resolve([entity("Acme HR")], embedder=embedder)

    assert len(resolution.entities) == 1
    assert embedder.calls == 0


async def test_resolution_is_order_independent() -> None:
    forward = await resolve([entity("Acme Inc.", confidence=0.7), entity("ACME", confidence=0.95)])
    backward = await resolve([entity("ACME", confidence=0.95), entity("Acme Inc.", confidence=0.7)])

    assert [e.name for e in forward.entities] == [e.name for e in backward.entities]


# ------------------------------------------------------------- the token vocabulary


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Indian SMBs", {"indian", "smb"}),
        ("Indian SMB market", {"indian", "smb", "market"}),
        ("Acme HR", {"acme"}),
        ("Beta Payroll Services", {"beta", "payroll", "service"}),
    ],
    ids=["plural", "singular", "short-token-dropped", "suffix"],
)
def test_block_tokens_are_normalised_and_crudely_singularised(
    name: str, expected: set[str]
) -> None:
    """The *blocking* set. Short words are dropped — "HR" and "AI" would put half
    the graph in one block — and a trailing `s` is folded, which is what makes
    "SMBs" meet "SMB"."""
    assert tokens(name) == expected


def test_comparing_keeps_the_short_words_that_blocking_drops() -> None:
    """The distinction a test had to find. With "HR" dropped, "Acme HR" reduces to
    "Acme", which is contained in every Acme-prefixed name — so the guard waved
    through the brand-sharing merge it exists to refuse."""
    assert tokens("Acme HR") == {"acme"}, "for blocking"
    assert tokens("Acme HR", min_length=1) == {"acme", "hr"}, "for comparing"
    assert not names_may_be_one_entity("Acme HR", "Acme Payroll")


def test_the_plural_fold_is_wrong_in_the_safe_direction() -> None:
    """Cruder than a stemmer, on purpose. A bad fold makes two tokens *differ*,
    which refuses a merge — and a missed merge is visible in the review screen,
    while a wrong merge deletes an entity quietly."""
    assert tokens("ministries") != tokens("ministry"), "missed, not wrongly merged"
    assert tokens("ministries") == {"ministrie"}, "folded crudely, and consistently"
    assert not names_may_be_one_entity("ministries", "ministry")


def test_spacing_is_not_a_difference() -> None:
    assert names_may_be_one_entity("Acme HR", "AcmeHR")
    assert names_may_be_one_entity("Acme HR", "acme  hr")


async def test_the_same_name_found_twice_is_citations_not_a_merge_decision() -> None:
    """Found on a live build. Overlapping chunks mean one company arrives twice
    under one spelling on most builds: that is two citations for one entity, not a
    decision anyone needs to review — and the entity is certainly not an alias of
    itself."""
    resolution = await resolve(
        [
            entity("Indian SMBs", kind="market", confidence=0.95, provenance=(span("doc_1"),)),
            entity("Indian SMBs", kind="market", confidence=0.90, provenance=(span("doc_2"),)),
        ]
    )

    [market] = resolution.entities
    assert market.aliases == (), "a name is not an alias of itself"
    assert len(market.provenance) == 2, "both citations kept"
    assert resolution.merges == [], "nothing a reviewer needs to undo"


async def test_a_real_spelling_fold_is_still_recorded_alongside_duplicate_mentions() -> None:
    resolution = await resolve(
        [
            entity("ACME", confidence=0.95, provenance=(span("doc_1"),)),
            entity("ACME", confidence=0.90, provenance=(span("doc_2"),)),
            entity("Acme Inc.", confidence=0.80, provenance=(span("scenario"),)),
        ]
    )

    [acme] = resolution.entities
    assert acme.aliases == ("Acme Inc.",)
    assert len(acme.provenance) == 3
    [record] = resolution.merges
    assert record.folded_names == ("Acme Inc.",), "only the spelling that differed"
