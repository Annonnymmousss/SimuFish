"""`keyword_query`: turning prose into something `websearch_to_tsquery` can use.

The default is the whole problem. Both `websearch_to_tsquery` and
`plainto_tsquery` **AND** their terms, so a question passed through verbatim
becomes a conjunction of five words and matches no memory at all — the keyword
half of hybrid search would contribute nothing and nothing would look broken.
"""

from __future__ import annotations

from app.memory.retrieval import keyword_query


def test_terms_are_joined_with_or_because_and_matches_nothing() -> None:
    assert keyword_query("Beta Payroll charging per seat") == (
        "Beta OR Payroll OR charging OR per OR seat"
    )


def test_an_identifier_survives_untouched() -> None:
    """`PR-4410` lexes to the phrase `'pr' <-> '-4410'`, which matches that
    invoice and not `PR-4409`. Stripping punctuation here would throw away the
    one thing keyword search is unambiguously better at."""
    assert keyword_query("PR-4410") == "PR-4410"
    assert keyword_query("invoice PR-4411") == "invoice OR PR-4411"


def test_an_empty_query_yields_an_empty_expression() -> None:
    """Which Postgres turns into a tsquery matching nothing, rather than an
    error — so hybrid search degrades to dense-only."""
    assert keyword_query("") == ""
    assert keyword_query("   ") == ""


def test_the_operators_websearch_reserves_are_not_passed_through() -> None:
    """A query containing the bare word OR would otherwise become `OR OR OR`."""
    assert keyword_query("price OR floor") == "price OR floor"
    assert keyword_query("AND") == ""
