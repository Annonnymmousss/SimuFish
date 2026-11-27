"""World objects: what a scenario becomes once it has been read.

**Closed enums rather than free text**, everywhere a closed set is honest. Two
reasons, and the second is the one that matters more. The first is the prompt
contract's: every constraint the schema expresses is one the repair loop can quote
back to a model that broke it. The second is that an open type set is not a type
set — if a model may invent `relationship_type`, then `competes_with`,
`competitor_of` and `rivals` all appear in the same graph, every query has to know
all three, and the day one of them is misspelled nothing fails, it just quietly
stops matching. A closed set makes extraction *decide*, and a wrong decision is
visible in a way a novel label is not.

What is deliberately **not** here: `attrs{}` on an entity (PRD 5.1). Nothing reads
or writes it yet, and a free-form bag added in advance is the open-ended field this
module's whole argument is against — it would arrive already full of whatever the
first extraction prompt felt like putting in it.

Identity is the **normalised name**, not a surrogate id. Entities arrive from text,
so two mentions of one company are one entity or two depending on how the name is
spelled; a uuid would let both exist and look fine. Resolution folds the spellings
and `World` refuses to hold two entities whose names normalise alike, which is the
same rule stated once as a transformation and once as an invariant.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

EntityType = Literal["company", "product", "market", "regulation", "channel", "person"]
RelationshipType = Literal[
    "competes_with", "regulates", "invests_in", "follows", "supplies", "buys_from"
]
#: `code` rules are arithmetic the referee enforces; `llm` rules need judgement.
RuleKind = Literal["budget", "capacity", "legal", "diffusion", "pricing"]
Enforcement = Literal["code", "llm"]

#: The roster of PRD 6, tier 2. An archetype is not a label on a persona — it is
#: what decides which actions the persona is allowed to take at all.
Archetype = Literal[
    "customer_smb",
    "customer_enterprise",
    "incumbent",
    "investor",
    "influencer",
    "regulator",
    "journalist",
    "startup",
]
#: Every action any archetype can take. `ARCHETYPE_ACTIONS` says who may take which.
ActionName = Literal[
    "wait",
    "trial",
    "buy",
    "churn",
    "post",
    "reply",
    "dm",
    "request_rfp",
    "escalate_to_legal",
    "price_change",
    "launch_feature",
    "fud_post",
    "poach",
    "invest",
    "pass",
    "publish_memo",
    "pressure_founder",
    "review",
    "amplify",
    "criticise",
    "inquiry",
    "warning",
    "fine",
    "no_action",
    "interview",
    "publish_story",
    "launch",
    "campaign",
    "hire",
    "respond",
]
#: The dials a persona has. Closed, because a trait nothing reads is decoration:
#: each of these is meant to be read by retrieval weighting or by the referee.
Trait = Literal[
    "risk_tolerance",
    "price_sensitivity",
    "trend_following",
    "patience",
    "skepticism",
    "herd_bias",
    "verbosity",
    "temperature",
]
#: What a persona can run out of. `budget` and `capacity` rules are arithmetic over
#: exactly these, which is why they are a closed set and not a free-form bag.
Resource = Literal["budget", "headcount", "attention", "inventory", "credibility"]

#: Below this, an extraction is reported as unclear rather than acted on.
MIN_CONFIDENCE = 0.6

#: A fraction, used for confidences, strengths, traits and trust alike.
type Fraction = Annotated[float, Field(ge=0.0, le=1.0)]

#: Who may do what (PRD 6, tier 2). `wait` is universal: a loop needs a legal
#: no-op, and the first live round showed that an agent with nothing to go on
#: waiting is the honest answer rather than a failure to answer.
ARCHETYPE_ACTIONS: Mapping[Archetype, frozenset[ActionName]] = {
    "customer_smb": frozenset({"wait", "trial", "buy", "churn", "post", "reply", "dm"}),
    "customer_enterprise": frozenset(
        {
            "wait",
            "trial",
            "buy",
            "churn",
            "post",
            "reply",
            "dm",
            "request_rfp",
            "escalate_to_legal",
        }
    ),
    "incumbent": frozenset({"wait", "price_change", "launch_feature", "fud_post", "poach"}),
    "investor": frozenset({"wait", "invest", "pass", "publish_memo", "pressure_founder"}),
    "influencer": frozenset({"wait", "post", "review", "amplify", "criticise"}),
    "regulator": frozenset({"wait", "inquiry", "warning", "fine", "no_action"}),
    "journalist": frozenset({"wait", "interview", "publish_story"}),
    "startup": frozenset({"wait", "price_change", "launch", "campaign", "hire", "respond"}),
}


class Provenance(BaseModel):
    """Where in the sources an extracted item actually came from.

    Offsets are absolute **within the document**, not within the chunk that
    happened to be sent to the model: change the chunk budget and every boundary
    moves, while "characters 1,204 to 1,251 of the seed document" is still the
    same sentence. A report can only cite what it can point at (PRD 10), so this
    is the difference between a finding and an assertion.

    Attached by the pipeline, never asked of the model. A model asked for a chunk
    index will supply one, and it will be plausible.

    **The span is the authority, not the `evidence` string beside it.** Each span
    records where one *mention* was found, and resolution unions the spans of the
    spellings it folds — so after a merge an entity's spans may include one whose
    words differ from the single `evidence` quote the surviving spelling kept.
    Nothing is lost, because the offsets are absolute: slicing the document at the
    span yields the exact words that supported it. A live build found this, and the
    right response was to write the rule down rather than to make the merge throw
    a citation away.
    """

    model_config = ConfigDict(frozen=True)

    #: `scenario`, or `doc_1`, `doc_2`... as the builder labelled the sources.
    doc: str = Field(min_length=1, max_length=64)
    #: Which chunk of that document the quote was found in.
    chunk: int = Field(ge=0)
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("a span must end after it starts")
        return self

    @property
    def length(self) -> int:
        return self.end - self.start


# What the *model* returns, and what the *world* holds, are deliberately two
# shapes. The draft is the output contract an extraction prompt is given, so it
# contains exactly what a model can honestly produce — and nothing else, because
# a field in the contract is an invitation. `aliases` and `provenance` are facts
# about the corpus that the pipeline establishes afterwards: one by resolving
# duplicate spellings, the other by finding the quote in the source.


class DraftEntity(BaseModel):
    """A node of the world graph, as extraction returns it."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    type: EntityType
    summary: str = Field(min_length=3, max_length=300)
    confidence: Fraction
    #: Quoted from the source text, so every entity can be traced back to it.
    #: Verified against the source, not trusted: see `app/agents/chunking.py`.
    evidence: str = Field(min_length=3, max_length=400)


class Entity(DraftEntity):
    """A node of the world graph, once the pipeline has placed it."""

    #: Alternative spellings folded in during resolution.
    aliases: tuple[str, ...] = ()
    #: Every span that supports this entity. Plural because resolution unions the
    #: provenance of the spellings it folds, and because overlapping chunks mean
    #: one mention can legitimately be found twice.
    provenance: tuple[Provenance, ...] = ()

    @property
    def key(self) -> str:
        """Normalised identity: what resolution deduplicates on."""
        return normalise(self.name)

    @property
    def cited(self) -> bool:
        return bool(self.provenance)


class DraftRelationship(BaseModel):
    """An edge, as extraction returns it. Both endpoints must be known entities."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    source: str = Field(min_length=1, max_length=120)
    target: str = Field(min_length=1, max_length=120)
    type: RelationshipType
    strength: Fraction
    confidence: Fraction
    #: The words that assert this relationship. An edge is a claim about the world
    #: and needs a source like any other.
    evidence: str = Field(min_length=3, max_length=400)
    note: str = Field(default="", max_length=200)


class Relationship(DraftRelationship):
    """An edge of the world graph, once the pipeline has placed it."""

    provenance: tuple[Provenance, ...] = ()


class DraftRule(BaseModel):
    """A hard constraint, as derivation returns it."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    kind: RuleKind
    statement: str = Field(min_length=5, max_length=300)
    enforced_by: Enforcement
    confidence: Fraction
    #: What in the sources imposes this constraint. A rule nobody can point at is
    #: a rule the model invented, and it will be enforced on every agent.
    evidence: str = Field(min_length=3, max_length=400)


class WorldRule(DraftRule):
    """A hard constraint of the world.

    `enforced_by` is the important field: anything the referee can compute, it
    computes, because a model doing arithmetic is a source of drift (PRD 9.3).
    """

    provenance: tuple[Provenance, ...] = ()


class AgentProfile(BaseModel):
    """One inhabitant of the world, frozen before the run starts (PRD 5.1).

    Frozen is the point: a persona that drifts mid-run makes two runs
    incomparable, and comparability is the only thing that makes a result mean
    anything (PRD 11.1). Everything that *changes* during a run — memories,
    beliefs, what the agent has spent — lives elsewhere and refers back to this.

    `frozen=True` blocks reassignment, not mutation of a mapping already inside;
    what it buys is that every invariant below was true at construction and no
    attribute can be swapped out afterwards. The guarantee that a run's persona
    cannot be edited at all is the storage boundary's (4.5), not a dataclass's.
    """

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")

    agent_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    archetype: Archetype
    name: str = Field(min_length=1, max_length=120)
    #: What this agent is trying to do, in its own terms. At least one, because an
    #: agent with no goal has nothing to decide with.
    goals: tuple[Annotated[str, Field(min_length=3, max_length=200)], ...] = Field(min_length=1)
    traits: Mapping[Trait, Fraction] = Field(default_factory=dict)
    #: Sentences this agent takes as true at round zero. They become its first
    #: memories, which is why they are plain text rather than triples.
    initial_beliefs: tuple[Annotated[str, Field(min_length=3, max_length=300)], ...] = ()
    resources: Mapping[Resource, Annotated[float, Field(ge=0.0)]] = Field(default_factory=dict)
    #: What this agent may do. Validated against its archetype, so "an agent
    #: cannot emit anything outside its own action set" is true by construction
    #: rather than by the referee remembering to check.
    action_set: tuple[ActionName, ...] = Field(min_length=1)
    #: How far this agent trusts others, by agent id. A weight on retrieval, so a
    #: pointer to nobody would silently weight nothing.
    trust: Mapping[str, Fraction] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len(set(self.action_set)) != len(self.action_set):
            raise ValueError("action_set contains duplicates")
        allowed = ARCHETYPE_ACTIONS[self.archetype]
        if illegal := sorted(set(self.action_set) - allowed):
            raise ValueError(
                f"{self.archetype} may not {', '.join(illegal)}; "
                f"allowed: {', '.join(sorted(allowed))}"
            )
        if self.agent_id in self.trust:
            raise ValueError("an agent cannot hold a trust weight for itself")
        return self

    @property
    def allowed_actions(self) -> frozenset[ActionName]:
        """What the archetype permits, which may be wider than this agent's set."""
        return ARCHETYPE_ACTIONS[self.archetype]


class World(BaseModel):
    """A scenario, read: typed, de-duplicated and reviewed (PRD 5.1).

    Immutable once a run references it — enforced at the storage boundary in 4.5,
    but true here too, because every invariant below is checked on construction
    and a frozen object cannot be edited out of compliance afterwards. Editing
    means building the next version.

    The invariants are the deliverable. Each one is a bug that would otherwise
    surface halfway through a twenty-minute run:

    * **Entity names are unique under normalisation.** Two spellings of one
      company in one graph means every retrieval splits its evidence between them.
    * **No relationship points at a name that is not here.** Extraction is capable
      of inventing a node by naming it in an edge; so is a reviewer.
    * **No self-loops.** An edge from a thing to itself asserts nothing.
    * **No agent trusts an id that does not exist**, which is the same bug as a
      dangling edge wearing different clothes.
    """

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")

    id: UUID
    scenario_id: UUID
    version: int = Field(ge=1)
    #: At least one entity: a run over an empty world cannot produce a finding.
    entities: tuple[Entity, ...] = Field(min_length=1)
    relationships: tuple[Relationship, ...] = ()
    rules: tuple[WorldRule, ...] = ()
    agent_profiles: tuple[AgentProfile, ...] = ()
    #: A world is never used unreviewed (PRD 4.5). False until someone says so.
    approved_by_human: bool = False

    @model_validator(mode="after")
    def _check(self) -> Self:
        self._check_entities()
        self._check_relationships()
        self._check_agents()
        return self

    def _check_entities(self) -> None:
        keys: dict[str, str] = {}
        for entity in self.entities:
            if (clash := keys.get(entity.key)) is not None:
                raise ValueError(
                    f"entities {clash!r} and {entity.name!r} are the same entity "
                    "once their names are normalised"
                )
            keys[entity.key] = entity.name

    def _check_relationships(self) -> None:
        names = self.entity_names
        for edge in self.relationships:
            if dangling := sorted({edge.source, edge.target} - names):
                raise ValueError(
                    f"relationship {edge.source!r} -> {edge.target!r} names "
                    f"{', '.join(repr(name) for name in dangling)}, which is not an entity here"
                )
            if edge.source == edge.target:
                raise ValueError(f"relationship {edge.source!r} joins an entity to itself")

    def _check_agents(self) -> None:
        ids = [profile.agent_id for profile in self.agent_profiles]
        if len(set(ids)) != len(ids):
            raise ValueError("agent_profiles contains duplicate agent ids")
        known = set(ids)
        for profile in self.agent_profiles:
            if unknown := sorted(set(profile.trust) - known):
                raise ValueError(
                    f"{profile.agent_id} trusts {', '.join(unknown)}, who are not in this world"
                )

    @property
    def entity_names(self) -> frozenset[str]:
        return frozenset(entity.name for entity in self.entities)

    @property
    def agent_ids(self) -> tuple[str, ...]:
        """In declaration order, because the round's fan-out is built from it."""
        return tuple(profile.agent_id for profile in self.agent_profiles)

    @property
    def code_enforced_rules(self) -> tuple[WorldRule, ...]:
        """The rules the referee computes rather than asks a model about (PRD 9.3)."""
        return tuple(rule for rule in self.rules if rule.enforced_by == "code")

    def entity(self, name: str) -> Entity | None:
        """By exact name, or by any alias resolution folded into it."""
        for candidate in self.entities:
            if name == candidate.name or name in candidate.aliases:
                return candidate
        return None


#: Word-shaped, since punctuation is already stripped before matching.
_LEGAL_SUFFIXES = (
    "incorporated",
    "corporation",
    "limited",
    "inc",
    "llc",
    "ltd",
    "corp",
    "plc",
    "gmbh",
    "pvt",
    "co",
)


class MergeRecord(BaseModel):
    """One resolution decision, with everything needed to undo it.

    "Reversible" is the requirement, and it is why this holds the folded entities
    whole rather than just their names: restoring one means putting back its type,
    summary, confidence and citations, none of which the surviving entity keeps.
    Over-merging two real competitors is the expensive failure mode here, so the
    record is written to be read by a human who suspects exactly that.
    """

    model_config = ConfigDict(frozen=True)

    #: The name that survived, and which the folded ones now point at.
    survivor: str
    #: The entities folded into it, kept whole so the merge can be undone.
    folded: tuple[Entity, ...] = ()
    #: Which rule fired: identical once normalised, or close enough once embedded.
    rule: Literal["normalised", "embedded"]
    #: Cosine similarity for an `embedded` merge; `None` for a `normalised` one,
    #: where the names are the same string and a score would be noise.
    similarity: float | None = None

    @property
    def folded_names(self) -> tuple[str, ...]:
        return tuple(entity.name for entity in self.folded)


#: Tokens shorter than this are too common to block or compare on: "HR", "AI",
#: "of" would put half the graph in one block and tell us nothing.
MIN_TOKEN_LENGTH = 3


def tokens(name: str, *, min_length: int = MIN_TOKEN_LENGTH) -> frozenset[str]:
    """The comparable words of a name, normalised and crudely singularised.

    `min_length` is here because blocking and comparing want different answers.
    A *block* key must drop short words — "HR" and "AI" would put half the graph
    into one block and tell nobody anything. A *comparison* must keep them, and a
    test found out why: with short words dropped, "Acme HR" reduces to "Acme",
    which is contained in "Acme Payroll" and in every other Acme-prefixed name,
    so the containment guard waved through exactly the brand-sharing merge it
    exists to refuse. The short word was the whole difference between them.

    Plurals are folded by stripping a trailing `s` because the motivating case is
    exactly that: a live build produced both "Indian SMB market" and "Indian SMBs"
    for one thing. Deliberately cruder than a stemmer — `ministries` folds to
    `ministrie` and does not meet `ministry` — and that is the acceptable
    direction to be wrong in, because a bad fold makes two tokens *differ*, which
    refuses a merge. A missed merge is visible in the review screen; a wrong merge
    deletes an entity nobody was looking at. A real stemmer is the upgrade when
    this starts to hurt.
    """
    return frozenset(
        _singular(token) for token in normalise(name).split() if len(token) >= min_length
    )


def _singular(token: str) -> str:
    return token[:-1] if len(token) > MIN_TOKEN_LENGTH and token.endswith("s") else token


def compact(name: str) -> str:
    """The name with every separator removed, so "AcmeHR" meets "Acme HR"."""
    return normalise(name).replace(" ", "")


def names_may_be_one_entity(left: str, right: str) -> bool:
    """A lexical precondition on merging, and the reason it exists is measured.

    Cosine similarity over short noun phrases is dominated by their shared domain
    rather than by their identity: `BAAI/bge-small-en-v1.5` scores "labour
    ministry" against "finance ministry" at **0.779**, which is *above* a genuine
    duplicate pair in the same measurement ("labour ministry" against "Labour
    ministry payroll data regulation", 0.773). No threshold separates those two
    cases, so a threshold alone cannot be the decision.

    What does separate them is that one name's words are contained in the other's.
    A longer name that adds detail to a shorter one ("Beta Payroll" inside "Beta
    Payroll Services") is a plausible second mention of the same thing; two names
    that each carry a word the other lacks are two things. Embedding similarity
    then confirms the containment is not a coincidence — "HR" is inside "Acme HR"
    without being it.
    """
    # Every word, including the short ones: see `tokens`.
    left_tokens, right_tokens = tokens(left, min_length=1), tokens(right, min_length=1)
    if (
        left_tokens
        and right_tokens
        and (left_tokens <= right_tokens or right_tokens <= left_tokens)
    ):
        return True
    # Spacing is not a difference: "AcmeHR" and "Acme HR" are one name typed twice.
    return compact(left) == compact(right)


def normalise(name: str) -> str:
    """Fold case, punctuation and legal suffixes, so "Acme Inc." == "ACME".

    Deliberately conservative: it only removes what is never meaningful. Phase 4
    adds embedding similarity for the cases this cannot catch, where the risk of
    merging two genuinely different competitors starts to matter.
    """
    kept = "".join(character if character.isalnum() else " " for character in name.lower())
    folded = " ".join(kept.split())
    # Iteratively, because "Acme Pvt Ltd" carries two of them.
    changed = True
    while changed:
        changed = False
        for suffix in _LEGAL_SUFFIXES:
            if folded.endswith(f" {suffix}"):
                folded = folded[: -len(suffix) - 1].strip()
                changed = True
                break
    return folded
