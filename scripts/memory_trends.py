"""Append measured regression snapshots; render a portable Markdown/SVG trend."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Literal

from pydantic import Field
from tests.evals.memory_cases import FixtureModel
from tests.evals.memory_regression import Snapshot


class HistoryEntry(FixtureModel):
    passed: bool
    snapshot: Snapshot


class History(FixtureModel):
    version: Literal[1] = 1
    entries: list[HistoryEntry] = Field(default_factory=list)


def append_history(path: Path, current: Snapshot, passed: bool) -> None:
    history = History.model_validate_json(path.read_text()) if path.exists() else History()
    if any(e.snapshot.created_at == current.created_at for e in history.entries):
        raise ValueError("duplicate history timestamp")
    history.entries.append(HistoryEntry(passed=passed, snapshot=current))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(history.model_dump_json(indent=2) + "\n")
    path.with_suffix(".svg").write_text(render_chart(history))
    lines = [
        "# Memory regression trends",
        "",
        "Actual manual runs; timings and cache costs are in companion reports. "
        "Dates below are UTC. P@5 retains its standard five-slot denominator. "
        "Semantic rates use the same frozen sample (n=2 per dimension), not fresh answers.",
        "",
        f"![Retrieval trends]({path.with_suffix('.svg').name})",
        "",
        "| run (UTC) | gate | P@5 | Recall@10 | nDCG@10 | extraction | multi-round | "
        "temporal | updates | abstention |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for entry in history.entries:
        snap = entry.snapshot
        r = snap.ranking["full"]
        values = [r[m].value for m in ("precision_at_5", "recall_at_10", "ndcg_at_10")]
        values += [
            snap.dimensions[d].value
            for d in ("extraction", "multi_round", "temporal", "knowledge_updates", "abstention")
        ]
        lines.append(
            f"| {snap.created_at} | {'pass' if entry.passed else 'FAIL'} | "
            + " | ".join(f"{v:.3f}" for v in values)
            + " |"
        )
    path.with_suffix(".md").write_text("\n".join(lines) + "\n")


def render_chart(history: History) -> str:
    width, height = 760, 300
    left, top, plot_w, plot_h = 55, 35, 650, 210
    items = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        '<text x="55" y="20" font-family="sans-serif" font-size="14">'
        "Full retriever: measured ranking trends (0-1)</text>",
    ]
    for tick in (0, 0.25, 0.5, 0.75, 1):
        y = top + plot_h * (1 - tick)
        items += [
            f'<path d="M{left} {y}h{plot_w}" stroke="#ddd"/>',
            f'<text x="10" y="{y + 5}" font-family="sans-serif" font-size="12">{tick:g}</text>',
        ]
    for metric, color, label, label_x in (
        ("precision_at_5", "#2563eb", "P@5", 55),
        ("recall_at_10", "#15803d", "Recall@10", 190),
        ("ndcg_at_10", "#b45309", "nDCG@10", 365),
    ):
        points = []
        for n, entry in enumerate(history.entries):
            x = left + plot_w * n / max(1, len(history.entries) - 1)
            y = top + plot_h * (1 - entry.snapshot.ranking["full"][metric].value)
            points.append(f"{x:.2f},{y:.2f}")
            items.append(
                f'<circle cx="{x}" cy="{y}" r="3" fill="{color}"><title>'
                f"{escape(entry.snapshot.created_at)}</title></circle>"
            )
        items.append(
            f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" stroke-width="2"/>'
        )
        items.append(
            f'<text x="{label_x}" y="285" fill="{color}" font-family="sans-serif" '
            f'font-size="13">{label}</text>'
        )
    for n in range(len(history.entries)):
        x = left + plot_w * n / max(1, len(history.entries) - 1)
        items.append(
            f'<text x="{x}" y="265" text-anchor="middle" font-family="sans-serif" '
            f'font-size="11">run {n + 1}</text>'
        )
    return "\n".join([*items, "</svg>"]) + "\n"
