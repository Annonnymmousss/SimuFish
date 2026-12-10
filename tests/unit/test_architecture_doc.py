"""docs/ARCHITECTURE.md's diagram is generated from the imports and must stay current."""

from __future__ import annotations

from scripts.architecture import DOC, LAYERS, scan, updated


def test_the_architecture_diagram_matches_the_code() -> None:
    current = DOC.read_text()
    assert updated(current) == current, "run: python -m scripts.architecture"


def test_no_package_imports_upward() -> None:
    edges, _, _ = scan()
    upward = [(s, t) for s, t in edges if LAYERS.index(t) < LAYERS.index(s)]
    assert upward == []


def test_domain_and_memory_import_no_frameworks_the_contracts_forbid() -> None:
    _, frameworks, _ = scan()
    assert not frameworks["domain"] & {"FastAPI", "SQLAlchemy", "LangChain", "LangGraph"}
    assert not frameworks["memory"] & {"FastAPI", "LangChain", "LangGraph"}
