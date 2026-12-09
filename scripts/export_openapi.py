"""Write the API's OpenAPI schema to a file without starting the server.

`make types` feeds this file to `openapi-typescript`, so regenerating the
frontend's types no longer needs a running API or database. The schema comes from
the same app factory the server uses (routes are registered at construction; the
lifespan that opens the database never runs), so the generated types are
identical to those produced from a live `/openapi.json`.

Usage: python -m scripts.export_openapi <output.json>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from app.main import create_app


def openapi_schema() -> dict[str, Any]:
    """The schema FastAPI would serve at `/openapi.json`."""
    return create_app().openapi()


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m scripts.export_openapi <output.json>", file=sys.stderr)
        return 2
    target = Path(argv[0])
    # FastAPI's own key order is deterministic and is what a live /openapi.json serves;
    # sorting would reorder the generated types and make every regeneration a diff.
    target.write_text(json.dumps(openapi_schema(), indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
