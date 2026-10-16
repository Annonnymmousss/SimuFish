"""Layering guard: the inner layers must stay pure.

This runs as a plain AST scan so it is fast and needs no database, no network and
no import-linter invocation. `make imports` runs the full import-linter contracts
(pyproject [tool.importlinter]) on top of this.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"

FORBIDDEN: dict[str, set[str]] = {
    # domain/ is pure business logic: no frameworks, no I/O, no outer layers.
    "domain": {
        "fastapi",
        "starlette",
        "sqlalchemy",
        "alembic",
        "asyncpg",
        "httpx",
        "langchain",
        "langgraph",
        "structlog",
        "app.api",
        "app.core",
        "app.infra",
        "app.services",
        "app.llm",
        "app.memory",
    },
    # memory/ must stay portable: it may use infra/llm/core, but no web or agent framework.
    "memory": {
        "fastapi",
        "starlette",
        "langchain",
        "langgraph",
        "app.api",
        "app.services",
        "app.agents",
    },
}


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def violations(package_dir: Path, forbidden: set[str]) -> list[tuple[str, str]]:
    """Return (file, offending_module) pairs."""
    found: list[tuple[str, str]] = []
    for py_file in sorted(package_dir.rglob("*.py")):
        for module in imported_modules(py_file):
            for bad in forbidden:
                if module == bad or module.startswith(f"{bad}."):
                    found.append((py_file.name, module))
    return found


@pytest.mark.parametrize("layer", sorted(FORBIDDEN))
def test_inner_layer_is_pure(layer: str) -> None:
    found = violations(APP / layer, FORBIDDEN[layer])
    assert not found, f"app/{layer} must not import {found}"


def test_checker_detects_a_violation(tmp_path: Path) -> None:
    """The guard itself is guarded: a deliberate bad import must be caught."""
    (tmp_path / "bad.py").write_text("from sqlalchemy import select\nimport app.api.deps\n")
    found = violations(tmp_path, FORBIDDEN["domain"])
    assert {module for _, module in found} == {"sqlalchemy", "app.api.deps"}


def test_import_linter_contracts_are_configured() -> None:
    pyproject = (APP.parent / "pyproject.toml").read_text()
    assert "[tool.importlinter]" in pyproject
    assert "Layered architecture" in pyproject
