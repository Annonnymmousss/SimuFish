"""Deterministic Markdown from typed claims; model text never supplies link targets."""

import re
from urllib.parse import quote

from app.domain.reports import SECTION_TITLES, AnalystReport


def _plain(text: str) -> str:
    # Keep every model-provided field literal, including raw HTML and newlines.
    flattened = " ".join(text.split())
    flattened = flattened.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_{}\[\]()#+.!|~-])", r"\\\1", flattened)


def render_report(report: AnalystReport) -> str:
    lines = [
        "# Simulation report",
        "",
        "**Unverified draft — citation support has not been checked by the Critic.**",
        "",
        f"Observed through round {report.as_of_round}. Confidence values are model estimates, "
        "not groundedness scores.",
    ]
    for section in report.sections:
        lines.extend(["", f"## {SECTION_TITLES[section.name]}", ""])
        if section.status != "draft":
            lines.extend([f"Section status: {_plain(section.status)}.", ""])
        for claim in section.claims:
            citations = []
            for event_id in claim.citations:
                sources = [ref for ref in report.citation_sources if ref.event_id == event_id]
                label = _plain(f"e:{event_id}")
                if len(sources) == 1:
                    target = f"/runs/{sources[0].run_id}/events?event_id={quote(event_id, safe='')}"
                    citations.append(f"[{label}]({target})")
                else:
                    citations.append(f"\\[{label}\\] (unresolved)")
            lines.append(
                f"- **{claim.kind.capitalize()}** · confidence {claim.confidence:.2f} · "
                f"round {claim.round}: {_plain(claim.text)} {' '.join(citations)}"
            )
        if section.abstention:
            lines.extend(["", f"Evidence limits: {_plain(section.abstention)}"])
    lines.extend(["", "## Validity limits", "", _plain(report.caveat), ""])
    return "\n".join(lines)
