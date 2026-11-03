"""Building the retrieval query, rather than retrieving on whatever was to hand.

An agent about to act has a situation — the public feed, its own last move, a
message someone sent it — and a standing set of goals. None of that is a query.
Retrieving on the raw feed asks "what do I remember that resembles the last few
things that happened", which is not the question the agent needs answered, and
6.2 measured the damage from the other direction too: handing every word of a
question to the keyword half pulls in every memory containing *payroll* or
*vendors* and cost 0.224 nDCG on one probe.

So two texts are built, not one:

* **The dense query** is prose, because that is what an embedding wants. A
  situation summary plus the agent's goals reads like the memories it is meant to
  match — both are sentences about a market.
* **The keyword query** is a handful of *salient* tokens, because that is what a
  `tsquery` wants. Entity names, codes and numbers discriminate; "which", "firms"
  and "use" do not, and OR-ing them in is how a keyword half stops helping.

That asymmetry is the whole module. Everything else here is strategies for
producing the dense half, so 6.5's experiment can compare them on one corpus.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

#: Words that carry no discrimination in a keyword query. Deliberately short and
#: generic — this is not a domain stoplist, because a domain stoplist would have
#: to be rebuilt per scenario and would quietly decide what agents can recall.
#: Postgres's own English dictionary already drops true stopwords from the
#: `tsvector`; what this removes is the next layer up, the question-asking
#: scaffolding that survives stemming and matches everything.
_SCAFFOLDING: frozenset[str] = frozenset(
    word
    for group in (
        # interrogatives and copulas
        "what when where which who whom whose why how",
        "is are was were be been being do does did done have has had having",
        # modals
        "can could should would will shall may might must",
        # pronouns and determiners
        "i me my mine we our ours you your yours they them their theirs it its",
        "a an the this that these those there here",
        # conjunctions and prepositions
        "and or but if then else than as of to in on at by for with from about",
        "into over under again further once all any both each few more most",
        "other some such no nor not only own same so too very just now",
        # verbs that appear in almost every question an agent asks
        "allowed need want like tell say said know think",
    )
    for word in group.split()
)

#: An identifier: anything with a digit joined to letters or punctuation. These
#: are the tokens keyword search is unambiguously better at than embeddings —
#: 6.2 measured dense retrieval returning GST-88213 for a query of GST-88214.
_IDENTIFIER = re.compile(r"\b(?=[a-z0-9\-:/.]*\d)[a-z0-9][a-z0-9\-:/.]{2,}\b", re.IGNORECASE)
_WORD = re.compile(r"[A-Za-z][A-Za-z'\-]*|\d[\d,.:\-/]*")


@dataclass(frozen=True)
class QueryInputs:
    """What an agent has when it needs to remember something.

    `question` is the immediate intent — what the agent is about to decide.
    `situation` is the raw feed it can see. `goals` are standing objectives that
    do not change round to round, and `entities` are the salient names in its
    world, which Phase 4's resolution already made canonical.
    """

    question: str
    situation: str = ""
    goals: Sequence[str] = ()
    entities: Sequence[str] = ()


@dataclass(frozen=True)
class BuiltQuery:
    """What a retriever is actually given.

    `extra` carries additional dense queries for the multi-query strategy, which
    are retrieved separately and fused — rather than concatenated, because
    concatenating two questions produces an embedding that sits between them and
    matches neither.
    """

    dense: str
    keywords: str
    extra: tuple[str, ...] = ()
    #: The question as asked, when `dense` is not it — HyDE's hypothetical, for
    #: instance. Stages that read the query rather than embedding it use this.
    question: str = ""
    #: Which strategy produced this, for the ablation table and the inspector.
    strategy: str = "raw"
    notes: dict[str, str] = field(default_factory=dict)


class QueryStrategy(Protocol):
    @property
    def name(self) -> str: ...

    async def build(self, inputs: QueryInputs) -> BuiltQuery: ...


def salient_terms(text: str, entities: Sequence[str] = ()) -> list[str]:
    """The tokens worth giving a keyword search, in order of appearance.

    Three things are kept and everything else is dropped:

    * **identifiers** — anything containing a digit. `PR-4410`, `GST-88214`,
      `ISO-27001:2022`, `1,100`. These are the tokens a `tsvector` matches
      exactly and an embedding only approximately.
    * **entity names the agent's world contains**, matched case-insensitively
      against the canonical names resolution produced, so "gamma hr" in a
      question finds "Gamma HR" in a memory.
    * **capitalised words** not at the start of a sentence, as a fallback for
      proper nouns the entity list does not know yet.

    Question scaffolding is dropped. That is the fix for the dilution 6.2
    measured: a query of "which payroll vendors do firms like mine use" sends
    nothing to the keyword half rather than seven words that match everything,
    and the dense half answers it alone — which it was already doing well.
    """
    kept: list[str] = []
    seen: set[str] = set()

    def add(term: str) -> None:
        key = term.casefold()
        if key not in seen:
            seen.add(key)
            kept.append(term)

    # Spans are recorded so the word pass below cannot re-emit a fragment of an
    # identifier: `ISO-27001:2022` otherwise also yields `ISO-`, which matches
    # nothing and reads like a bug in the query.
    identifier_spans: list[tuple[int, int]] = []
    for match in _IDENTIFIER.finditer(text):
        add(match.group(0))
        identifier_spans.append(match.span())

    lowered = text.casefold()
    for entity in entities:
        if entity.casefold() in lowered:
            add(entity)

    # Anything already inside a matched entity name is not added separately.
    # "Beta Payroll" plus "Beta" plus "Payroll" is worse than the phrase alone:
    # `Payroll` matches every memory in a payroll scenario, which is the exact
    # dilution this function exists to prevent.
    covered = {part.casefold() for entity in kept for part in entity.split()}

    for index, match in enumerate(_WORD.finditer(text)):
        start, stop = match.span()
        if any(start < span_end and stop > span_start for span_start, span_end in identifier_spans):
            continue  # part of an identifier already added
        term = match.group(0).removesuffix("'s").removesuffix("'").rstrip("-")
        if len(term) < 4 or term.casefold() in _SCAFFOLDING or term.casefold() in covered:
            continue
        if any(character.isdigit() for character in term):
            continue  # an identifier the pattern above declined; not a keyword
        # `index > 0` keeps a sentence-initial capital from being read as a
        # proper noun: "Vendors raised prices" would otherwise send `Vendors` to
        # the keyword half, which is the dilution this function exists to avoid.
        # The cost is a proper noun in first position, which the entity list is
        # the proper mechanism for — and why a built query carries entity names.
        if term[0].isupper() and index > 0:
            add(term)
    return kept


def keyword_expression(terms: Sequence[str]) -> str:
    """Terms as a `websearch_to_tsquery` disjunction, quoting multi-word names.

    A quoted phrase is a phrase search in `websearch_to_tsquery`, which is what
    "Gamma HR" needs: unquoted it becomes `gamma OR hr`, and `hr` matches every
    memory in a payroll scenario.
    """
    quoted = [f'"{term}"' if " " in term else term for term in terms]
    return " OR ".join(quoted)


class RawFeedStrategy:
    """Retrieve on the situation as it arrives. The thing to beat.

    This is what a first implementation does, and it is a real baseline rather
    than a straw man: it is what you get by passing the prompt's context into the
    retriever, which is the obvious wiring.
    """

    name = "raw-feed"

    async def build(self, inputs: QueryInputs) -> BuiltQuery:
        text = (inputs.situation or inputs.question).strip()
        return BuiltQuery(
            dense=text,
            keywords=keyword_expression(salient_terms(text, inputs.entities)),
            question=inputs.question.strip(),
            strategy=self.name,
        )


class SituationSummaryStrategy:
    """The built query: intent first, then goals, then the salient names.

    Order matters more than it looks. An embedding of a long text is dominated by
    its bulk, so the question goes first and the situation is *not* included —
    the feed is what the agent can already see, and including it pulls the query
    toward whatever happened most recently rather than toward what is being
    decided. Goals are included because they are what makes a question
    answerable: "should I switch vendors" and "should I switch vendors, given a
    hard ceiling of 1,000 INR" want different memories.
    """

    name = "situation-summary"

    def __init__(self, *, include_goals: bool = True) -> None:
        self._include_goals = include_goals

    async def build(self, inputs: QueryInputs) -> BuiltQuery:
        parts = [inputs.question.strip()]
        if self._include_goals and inputs.goals:
            parts.append("Goals: " + "; ".join(inputs.goals))
        dense = " ".join(part for part in parts if part)
        # Salient terms come from the question and the goals, not the feed: the
        # feed's names are whatever was mentioned lately, which is the dilution
        # problem again in a different coat.
        terms = salient_terms(dense, inputs.entities)
        return BuiltQuery(
            dense=dense,
            keywords=keyword_expression(terms),
            question=inputs.question.strip(),
            strategy=self.name,
            notes={"terms": ", ".join(terms)},
        )


class MultiQueryStrategy:
    """Two dense queries — the intent, and the intent in terms of its goals.

    Fused by the retriever rather than concatenated. Concatenation produces one
    embedding sitting between two questions, matching neither well; two
    embeddings retrieved separately and merged by rank keep both.
    """

    name = "multi-query"

    def __init__(self, inner: QueryStrategy | None = None) -> None:
        self._inner = inner or SituationSummaryStrategy(include_goals=False)

    async def build(self, inputs: QueryInputs) -> BuiltQuery:
        primary = await self._inner.build(inputs)
        if not inputs.goals:
            return BuiltQuery(
                dense=primary.dense,
                keywords=primary.keywords,
                question=inputs.question.strip(),
                strategy=self.name,
                notes={"second": "(none: the agent has no stated goals)"},
            )
        second = f"{inputs.question.strip()} In light of: {'; '.join(inputs.goals)}"
        return BuiltQuery(
            dense=primary.dense,
            keywords=primary.keywords,
            extra=(second,),
            question=inputs.question.strip(),
            strategy=self.name,
            notes={"second": second},
        )
