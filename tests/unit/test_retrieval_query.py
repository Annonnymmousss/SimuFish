"""Query construction: what gets sent to each half, and what gets left out.

The measured result this module exists for: retrieving on the raw situation
scores 0.206 nDCG against 0.734 for the question alone. Passing prompt context
into a retriever is the obvious wiring and it loses two thirds of the quality,
because "what do I remember that resembles the last few things that happened" is
not the question an agent needs answered.

The second result is subtler. 6.2 found that OR-ing every word of a question
into the keyword half pulls in every memory containing a common word, and cost
0.224 nDCG on one probe. The fix is here: send the keyword half *salient* terms
or nothing at all.
"""

from __future__ import annotations

import pytest
from app.memory.query import (
    MultiQueryStrategy,
    QueryInputs,
    RawFeedStrategy,
    SituationSummaryStrategy,
    keyword_expression,
    salient_terms,
)

ENTITIES = ("Beta Payroll", "Gamma HR", "buyer_2", "logistics association")
GOALS = ("stay under the board ceiling of 1,000 INR per seat",)


def inputs(question: str, **overrides: object) -> QueryInputs:
    return QueryInputs(
        question=question,
        situation=str(overrides.get("situation", "")),
        goals=overrides.get("goals", ()),  # type: ignore[arg-type]
        entities=overrides.get("entities", ENTITIES),  # type: ignore[arg-type]
    )


# ------------------------------------------------------------- salient terms


def test_a_question_of_common_words_sends_nothing_to_the_keyword_half() -> None:
    """The dilution fix, and the whole reason this function exists.

    "which payroll vendors do firms like mine use" OR-ed into a tsquery matches
    every memory containing *payroll* or *vendors*. Sending nothing instead lets
    the dense half answer alone — which it was already doing well. Measured on
    the two probes 6.2 regressed: 0.431 to 0.604.
    """
    assert salient_terms("Which payroll vendors do firms like mine use?", ENTITIES) == []
    assert keyword_expression([]) == ""


def test_identifiers_are_always_kept() -> None:
    """The tokens keyword search is unambiguously better at: 6.2 measured dense
    retrieval returning GST-88213 for a query of GST-88214."""
    assert salient_terms("GST-88214", ENTITIES) == ["GST-88214"]
    assert salient_terms("invoice PR-4411 please", ENTITIES) == ["PR-4411"]
    assert salient_terms("certificate ISO-27001:2022", ENTITIES) == ["ISO-27001:2022"]


def test_entity_names_are_kept_as_phrases() -> None:
    """Unquoted, "Gamma HR" becomes `gamma OR hr`, and `hr` matches every memory
    in a payroll scenario."""
    assert salient_terms("How does Gamma HR's pricing compare?", ENTITIES) == ["Gamma HR"]
    assert keyword_expression(["Gamma HR", "buyer_2"]) == '"Gamma HR" OR buyer_2'


def test_a_words_inside_a_matched_entity_are_not_added_separately() -> None:
    """`"Beta Payroll" OR Beta OR Payroll` is worse than the phrase alone: the
    parts reintroduce the dilution the phrase avoids."""
    assert salient_terms("What is Beta Payroll charging per seat?", ENTITIES) == ["Beta Payroll"]


def test_possessives_are_trimmed() -> None:
    assert "HR's" not in salient_terms("Gamma HR's price", ENTITIES)
    assert salient_terms("about Acme's offer", ()) == ["Acme"]


def test_a_proper_noun_in_first_position_is_missed_and_that_is_the_trade() -> None:
    """A sentence-initial capital is not evidence of a proper noun, and treating
    it as one would send `Vendors` to the keyword half from "Vendors raised
    prices" — the dilution this module exists to avoid. The entity list is the
    mechanism for known names, which is why a built query carries them."""
    assert salient_terms("Acme raised its price", ()) == []
    assert salient_terms("Acme raised its price", ("Acme",)) == ["Acme"]


def test_an_identifier_does_not_also_yield_a_fragment_of_itself() -> None:
    """`ISO-27001:2022` once yielded `ISO-` alongside it, which matches nothing
    and reads like a bug in the query."""
    assert salient_terms("certificate ISO-27001:2022", ENTITIES) == ["ISO-27001:2022"]


def test_an_entity_is_matched_case_insensitively() -> None:
    """Resolution made the stored names canonical; a question will not be."""
    assert salient_terms("what did gamma hr say", ENTITIES) == ["Gamma HR"]


def test_a_sentence_initial_capital_is_not_a_proper_noun() -> None:
    assert salient_terms("Vendors raised prices", ()) == []
    assert salient_terms("The vendor Acme raised prices", ()) == ["Acme"]


def test_nothing_is_repeated() -> None:
    assert salient_terms("Gamma HR and Gamma HR again", ENTITIES) == ["Gamma HR"]


# ------------------------------------------------------------------ strategies


async def test_the_raw_feed_strategy_retrieves_on_the_situation() -> None:
    """Kept as a real baseline rather than a straw man: it is what passing the
    prompt's context into a retriever amounts to."""
    built = await RawFeedStrategy().build(
        inputs("What is Beta Payroll charging?", situation="Round 4. Lots happened.")
    )

    assert built.dense == "Round 4. Lots happened."
    assert built.question == "What is Beta Payroll charging?", "the question survives for reranking"


async def test_the_raw_feed_strategy_falls_back_to_the_question() -> None:
    built = await RawFeedStrategy().build(inputs("What is Beta Payroll charging?"))

    assert built.dense == "What is Beta Payroll charging?"


async def test_the_built_query_is_the_question_and_not_the_feed() -> None:
    """The feed is what the agent can already see. Including it pulls the query
    toward whatever happened most recently rather than toward what is being
    decided — measured at 0.206 nDCG against 0.750."""
    built = await SituationSummaryStrategy(include_goals=False).build(
        inputs("What is Beta Payroll charging?", situation="Round 4. Unrelated chatter.")
    )

    assert built.dense == "What is Beta Payroll charging?"
    assert "chatter" not in built.dense
    assert built.keywords == '"Beta Payroll"'


async def test_goals_can_be_included_and_measurably_should_not_be() -> None:
    """Kept configurable because the PRD asks for goals in the query, and
    measured at 0.586 nDCG against 0.750 without them: the goal text dominates
    the embedding and the query stops being about the question."""
    with_goals = await SituationSummaryStrategy().build(
        inputs("Should I switch vendors?", goals=GOALS)
    )
    without = await SituationSummaryStrategy(include_goals=False).build(
        inputs("Should I switch vendors?", goals=GOALS)
    )

    assert "Goals:" in with_goals.dense
    assert "1,000 INR" in with_goals.dense
    assert without.dense == "Should I switch vendors?"


async def test_multi_query_produces_a_second_query_rather_than_a_longer_one() -> None:
    """Concatenation gives one embedding sitting between two questions, matching
    neither. Two embeddings keep both, and the retriever fuses the rankings."""
    built = await MultiQueryStrategy().build(inputs("Should I switch vendors?", goals=GOALS))

    assert built.dense == "Should I switch vendors?"
    assert len(built.extra) == 1
    assert "1,000 INR" in built.extra[0]
    assert "Goals:" not in built.dense


async def test_multi_query_degrades_to_one_query_without_goals() -> None:
    built = await MultiQueryStrategy().build(inputs("Should I switch vendors?"))

    assert built.extra == ()
    assert "no stated goals" in built.notes["second"]


async def test_every_strategy_reports_which_one_it_was() -> None:
    """So the ablation table and the inspector can name the configuration."""
    question = inputs("What is Beta Payroll charging?", goals=GOALS)

    assert (await RawFeedStrategy().build(question)).strategy == "raw-feed"
    assert (await SituationSummaryStrategy().build(question)).strategy == "situation-summary"
    assert (await MultiQueryStrategy().build(question)).strategy == "multi-query"


@pytest.mark.parametrize(
    "strategy", [RawFeedStrategy(), SituationSummaryStrategy(), MultiQueryStrategy()]
)
async def test_the_question_is_always_carried_through(strategy: object) -> None:
    """Any stage that *reads* the query rather than embedding it needs the real
    question. Under HyDE those come apart, and a cross-encoder shown the
    invented one scored 0.591 against 0.777."""
    built = await strategy.build(inputs("What is Beta Payroll charging?", goals=GOALS))  # type: ignore[attr-defined]

    assert built.question == "What is Beta Payroll charging?"
