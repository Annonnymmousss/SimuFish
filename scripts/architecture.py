"""Generate the architecture diagram in docs/ARCHITECTURE.md from the real imports.

    python -m scripts.architecture          # rewrite the generated section
    python -m scripts.architecture --check  # exit 1 if the document is stale

A hand-drawn architecture diagram is right on the day it is drawn. This one is
read off the code: every `app.<package>` import between top-level packages is an
edge, labelled with how many modules make it, and the frameworks each package
imports are listed beside it. `tests/unit/test_architecture_doc.py` runs the
check, so a change that adds a dependency between layers also has to show up in
the picture a reader sees.
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
DOC = ROOT / "docs" / "ARCHITECTURE.md"
BEGIN = "<!-- BEGIN GENERATED: scripts/architecture.py -->"
END = "<!-- END GENERATED -->"

#: Highest to lowest; an edge may only point to the right (import-linter enforces it).
LAYERS = ("api", "workers", "services", "agents", "memory", "llm", "infra", "core", "domain")
#: Third-party packages worth naming on the diagram, by import root.
FRAMEWORKS = {
    "fastapi": "FastAPI",
    "starlette": "Starlette",
    "sqlalchemy": "SQLAlchemy",
    "langchain_core": "LangChain",
    "langchain_google_genai": "LangChain",
    "langchain_groq": "LangChain",
    "langchain_ollama": "LangChain",
    "langgraph": "LangGraph",
    "psycopg": "psycopg",
    "asyncpg": "asyncpg",
    "pgvector": "pgvector",
    "fastembed": "fastembed",
    "networkx": "networkx",
    "opentelemetry": "OpenTelemetry",
    "pydantic": "Pydantic",
}


def imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def scan() -> tuple[Counter[tuple[str, str]], dict[str, set[str]], Counter[str]]:
    """Edges (module counts), frameworks per package, and modules per package."""
    edges: Counter[tuple[str, str]] = Counter()
    frameworks: dict[str, set[str]] = defaultdict(set)
    modules: Counter[str] = Counter()
    for package in LAYERS:
        for path in sorted((APP / package).rglob("*.py")):
            modules[package] += 1
            targets: set[str] = set()
            for name in imports_of(path):
                parts = name.split(".")
                if parts[0] == "app" and len(parts) > 1 and parts[1] in LAYERS:
                    if parts[1] != package:
                        targets.add(parts[1])
                elif parts[0] in FRAMEWORKS:
                    frameworks[package].add(FRAMEWORKS[parts[0]])
            for target in targets:
                edges[(package, target)] += 1
    return edges, frameworks, modules


def render() -> str:
    edges, frameworks, modules = scan()
    lines = ["```mermaid", "flowchart TD"]
    for package in LAYERS:
        libs = ", ".join(sorted(frameworks.get(package, ()))) or "stdlib only"
        size = f"{modules[package]} module{'' if modules[package] == 1 else 's'}"
        lines.append(f'    {package}["<b>{package}/</b><br/>{size}<br/>{libs}"]')
    # Sorted by layer, not by discovery: set order varies with hash seeding, and a
    # doc that reorders itself between runs would fail its own staleness check.
    order = {name: index for index, name in enumerate(LAYERS)}
    for (source, target), count in sorted(
        edges.items(), key=lambda e: (order[e[0][0]], order[e[0][1]])
    ):
        lines.append(f"    {source} -->|{count}| {target}")
    lines.append("```")
    lines.append("")
    lines.append(
        "Each arrow is *may import*, labelled with the number of modules in the source "
        "package that import the target. Generated from the code by "
        "`python -m scripts.architecture`; do not edit by hand."
    )
    upward = [(s, t) for s, t in edges if LAYERS.index(t) < LAYERS.index(s)]
    if upward:
        lines.append("")
        lines.append(f"**Upward imports found:** {upward} (import-linter should be failing).")
    return "\n".join(lines)


def updated(document: str) -> str:
    head, found, rest = document.partition(BEGIN)
    _, closed, tail = rest.partition(END)
    if not found or not closed:
        # Without both markers a rewrite would drop everything after BEGIN.
        raise SystemExit(f"{DOC} needs both {BEGIN} and {END} markers")
    return f"{head}{BEGIN}\n{render()}\n{END}{tail}"


def cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="fail if the doc is out of date")
    args = parser.parse_args()
    current = DOC.read_text()
    fresh = updated(current)
    if args.check:
        if fresh != current:
            print(f"{DOC.relative_to(ROOT)} is stale: run python -m scripts.architecture")
            sys.exit(1)
        return
    DOC.write_text(fresh)
    print(f"wrote {DOC.relative_to(ROOT)}")


if __name__ == "__main__":
    cli()
