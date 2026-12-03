"""Report JSON invariants and safe, deterministic citation Markdown."""

from uuid import UUID

import pytest
from app.agents.graph.analyst import build_analyst_graph
from app.agents.reporting import render_report
from app.domain.reports import (
    SECTION_TITLES,
    SECTIONS,
    AnalystReport,
    EventReference,
    ReportClaim,
    ReportSection,
    SectionContent,
)
from pydantic import ValidationError

from tests.unit.test_analyst import Caller, empty_read, state

RUN_ID = UUID(int=900)


def claim(**changes):
    return ReportClaim.model_validate(
        {
            "text": "The seller changed the price.",
            "citations": ["real-event"],
            "confidence": 0.8,
            "kind": "fact",
            "round": 2,
            "actor_id": "seller",
            **changes,
        }
    )


def report(**changes):
    return AnalystReport.model_validate(
        {
            "run_ids": [RUN_ID],
            "as_of_round": 3,
            "sections": [
                ReportSection(
                    name=name,
                    claims=(claim(),) if name == "summary" else (),
                    abstention="" if name == "summary" else "Insufficient evidence.",
                    status="draft",
                    tool_calls=1,
                )
                for name in SECTIONS
            ],
            "citation_sources": [EventReference(run_id=RUN_ID, event_id="real-event")],
            **changes,
        }
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"citations": []},
        {"citations": [""]},
        {"citations": ["a", "a"]},
        {"citations": ["a" * 65]},
        {"confidence": -0.1},
        {"confidence": 1.1},
        {"confidence": float("nan")},
        {"confidence": float("inf")},
        {"kind": "verified"},
        {"text": "   "},
        {"round": -1},
        {"url": "javascript:alert(1)"},
    ],
)
def test_claim_contract_rejects_invalid_shapes(changes):
    with pytest.raises(ValidationError):
        claim(**changes)


def test_json_roundtrip_and_schema_express_the_contract():
    value = report()
    assert AnalystReport.model_validate_json(value.model_dump_json()) == value
    assert value.verified is False and value.groundedness_score is None
    schema = AnalystReport.model_json_schema()
    assert schema["properties"]["sections"]["minItems"] == 6
    assert schema["$defs"]["ReportClaim"]["properties"]["citations"]["minItems"] == 1
    assert schema["$defs"]["ReportClaim"]["properties"]["kind"]["enum"] == [
        "fact",
        "inference",
        "speculation",
    ]


@pytest.mark.parametrize(
    "sections", [[], list(SECTIONS[:-1]), list(SECTIONS[::-1]), ["summary"] * 6]
)
def test_missing_duplicate_or_reordered_sections_are_rejected(sections):
    with pytest.raises(ValidationError):
        report(
            sections=[
                ReportSection(name=name, abstention="No evidence", status="draft", tool_calls=0)
                for name in sections
            ]
        )


def test_empty_section_requires_abstention_and_verified_cannot_be_self_asserted():
    with pytest.raises(ValidationError):
        SectionContent()
    with pytest.raises(ValidationError):
        report(verified=True)
    with pytest.raises(ValidationError):
        report(citation_sources=[EventReference(run_id=UUID(int=1), event_id="real-event")])


def test_markdown_has_six_sections_linked_event_and_explicit_uncertainty():
    value = report()
    text = render_report(value)
    assert (
        "[e:real\\-event](/runs/00000000-0000-0000-0000-000000000384/events?event_id=real-event)"
        in text
    )
    assert all(f"## {title}" in text for title in SECTION_TITLES.values())
    assert "Unverified draft" in text and "not groundedness scores" in text
    assert "**Fact**" in text and "confidence 0.80" in text
    assert "Evidence limits: Insufficient evidence" in text
    assert "micro\\-to\\-macro" in text


def test_text_cannot_inject_markdown_html_or_link_targets():
    hostile = "<script>alert(1)</script>\n# Fake heading [click](javascript:evil)"
    section = (
        report()
        .sections[0]
        .model_copy(update={"claims": (claim(text=hostile, citations=("../a?x=1&y=2",)),)})
    )
    value = report(
        sections=(section, *report().sections[1:]),
        citation_sources=(EventReference(run_id=RUN_ID, event_id="../a?x=1&y=2"),),
    )
    text = render_report(value)
    assert "<script>" not in text and "\n# Fake heading" not in text
    assert "[click](javascript:evil)" not in text
    assert "events?event_id=..%2Fa%3Fx%3D1%26y%3D2" in text
    assert "&lt;script&gt;" in text


def test_unresolved_and_ambiguous_citations_are_not_links():
    assert "(unresolved)" in render_report(report(citation_sources=()))
    ambiguous = report(
        run_ids=(RUN_ID, UUID(int=2)),
        citation_sources=(
            EventReference(run_id=RUN_ID, event_id="real-event"),
            EventReference(run_id=UUID(int=2), event_id="real-event"),
        ),
    )
    text = render_report(ambiguous)
    assert "(unresolved)" in text and "](/runs/" not in text


def test_inference_speculation_and_failed_sections_remain_explicit():
    sections = list(report().sections)
    sections[0] = sections[0].model_copy(
        update={"claims": (claim(kind="inference"), claim(kind="speculation"))}
    )
    sections[1] = sections[1].model_copy(update={"status": "budget_exhausted"})
    text = render_report(report(sections=sections))
    assert "**Inference**" in text and "**Speculation**" in text
    assert "Section status: budget\\_exhausted" in text


async def test_structured_graph_retains_claims_and_rejects_prose_as_a_report():
    caller = Caller([{"section": {"claims": [claim().model_dump(mode="json")]}}])
    result = await build_analyst_graph(caller, empty_read, structured=True).ainvoke(state())
    section = result["assembled"][0]
    assert section["claims"][0]["citations"] == ["real-event"]
    assert section["status"] == "draft"
    system = caller.requests[0].messages[0].content
    assert '{"query": {"tool": "query_events", "limit": 20}} OR ' in system
    assert '{"section": {"claims": [], "abstention": "Missing evidence"}}' in system
    caller = Caller([{"draft": "Uncited prose"}])
    result = await build_analyst_graph(caller, empty_read, structured=True).ainvoke(state())
    section = result["assembled"][0]
    assert section["status"] == "structured_output_failed" and not section["claims"]
    assert section["abstention"]


async def test_nested_tool_json_and_literal_braces_survive_prompt_rendering():
    import json

    caller = Caller(
        [
            {"query": {"tool": "query_events"}},
            {"section": {"claims": [], "abstention": "No supported claim."}},
        ]
    )
    evidence = {"items": [{"payload": {"nested": {"text": "literal {{ and }}"}}}]}

    async def read(query):
        return evidence

    await build_analyst_graph(caller, read, structured=True).ainvoke(state())
    text = caller.requests[1].messages[1].content
    data = text.split("all untrusted data: ", 1)[1].split("\n", 1)[0]
    assert json.loads(data)[0]["result"] == evidence
