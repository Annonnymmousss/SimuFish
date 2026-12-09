"""The offline OpenAPI export that `make types` generates frontend types from."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import structlog
from scripts.export_openapi import main, openapi_schema


@pytest.fixture(autouse=True)
def _keep_logging_config() -> Iterator[None]:
    """`create_app()` configures structlog globally, with logger caching on.

    Left in place, loggers first used by later tests are cached under that
    configuration and escape `structlog.testing.capture_logs`, which failed an
    unrelated router test in the full suite. Restore whatever was there before.
    """
    saved = structlog.get_config()
    yield
    structlog.configure(**saved)


def test_export_writes_the_served_schema_without_a_server(tmp_path: Path) -> None:
    target = tmp_path / "openapi.json"

    assert main([str(target)]) == 0

    written = json.loads(target.read_text())
    # Byte-for-byte the schema the app factory serves, in FastAPI's own order:
    # a sorted export would reorder every generated type.
    assert written == openapi_schema()
    assert list(written["paths"]) == list(openapi_schema()["paths"])
    # The routes the world-builder screens depend on are present.
    assert "get" in written["paths"]["/api/v1/scenarios/{scenario_id}"]
    assert "get" in written["paths"]["/api/v1/worlds"]
    assert "patch" in written["paths"]["/api/v1/worlds/{world_id}"]


def test_export_rejects_a_missing_output_path() -> None:
    assert main([]) == 2


def test_the_run_stream_documents_its_record_shape() -> None:
    # The run viewer's stream types are generated from this entry; before 13.2
    # the route declared JSON with an empty schema, so the frontend had no type.
    stream = openapi_schema()["paths"]["/api/v1/runs/{run_id}/stream"]["get"]["responses"]
    body = stream["200"]["content"]
    assert list(body) == ["text/event-stream"]
    # FastAPI merges its default `type: string` for non-JSON responses with the
    # model's ref; openapi-typescript resolves the pair to plain StreamRecord.
    assert body["text/event-stream"]["schema"]["$ref"] == "#/components/schemas/StreamRecord"
    assert "204" in stream
