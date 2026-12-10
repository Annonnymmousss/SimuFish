"""Export a run to a JSON bundle, or import one.

    python -m scripts.bundle export <run_id> -o run.bundle.json.gz [--no-checkpoints]
    python -m scripts.bundle import run.bundle.json.gz [--skip-existing]

A path ending in `.gz` is written gzipped (with a fixed timestamp, so the same
run still yields the same bytes); imports detect gzip by its magic bytes.
Bundles are mostly repeated keys and base64, so they shrink about 7x, which is
what lets a demo run live in git under the repo's 512 KB file limit.

The same service backs `GET /api/v1/runs/{id}/bundle` and
`POST /api/v1/runs/bundles`. `make demo` imports every bundle in `demo/`.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

from app.core.config import get_settings
from app.core.errors import AppError, ConflictError
from app.core.logging import configure_logging, get_logger
from app.infra.db import Database
from app.services.bundles import BundleService

_log = get_logger("scripts.bundle")


def write_bundle(path: Path, bundle: dict[str, Any]) -> None:
    data = (json.dumps(bundle, separators=(",", ":")) + "\n").encode()
    if path.suffix == ".gz":
        data = gzip.compress(data, compresslevel=9, mtime=0)
    path.write_bytes(data)


def read_bundle(path: Path) -> Any:
    data = path.read_bytes()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return json.loads(data)


async def export(run_id: UUID, *, checkpoints: bool) -> dict[str, Any]:
    db = Database(get_settings().database_url, pool_size=2, max_overflow=0)
    try:
        return await BundleService(db).export(run_id, checkpoints=checkpoints)
    finally:
        await db.dispose()


async def import_(bundles: list[dict[str, Any]], *, skip_existing: bool) -> int:
    db = Database(get_settings().database_url, pool_size=2, max_overflow=0)
    imported = 0
    try:
        service = BundleService(db)
        for bundle in bundles:
            try:
                run_id = await service.import_(bundle)
            except ConflictError as error:
                if skip_existing and "already exists" in error.message:
                    _log.info("bundle.skipped", run_id=bundle.get("run_id"), reason="exists")
                    continue
                raise
            imported += 1
            _log.info("bundle.imported", run_id=str(run_id))
    finally:
        await db.dispose()
    return imported


def cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    out = sub.add_parser("export")
    out.add_argument("run_id", type=UUID)
    out.add_argument("-o", "--output", required=True, type=Path)
    out.add_argument("--no-checkpoints", action="store_true")
    into = sub.add_parser("import")
    into.add_argument("paths", nargs="+", type=Path)
    into.add_argument("--skip-existing", action="store_true", help="idempotent re-runs")
    args = parser.parse_args()
    configure_logging(get_settings())
    try:
        if args.command == "export":
            bundle = asyncio.run(export(args.run_id, checkpoints=not args.no_checkpoints))
            write_bundle(args.output, bundle)
            _log.info("bundle.exported", path=str(args.output), bytes=args.output.stat().st_size)
        else:
            bundles = [read_bundle(path) for path in args.paths]
            asyncio.run(import_(bundles, skip_existing=args.skip_existing))
    except AppError as error:
        _log.error("bundle.failed", code=error.code, reason=error.message)
        sys.exit(1)


if __name__ == "__main__":
    cli()
