"""Run the Phase 12 gate offline; a missing database or skipped test cannot pass."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core.config import Settings
from app.infra.db import Database
from tests.evals.grounding import REVIEWS, score


async def preflight() -> None:
    db = Database(Settings().test_database_url)
    try:
        await db.ping()
    finally:
        await db.dispose()


def main() -> int:
    try:
        asyncio.run(preflight())
    except Exception:
        print("Grounding gate requires the test PostgreSQL database; run make db.", file=sys.stderr)
        return 1
    with TemporaryDirectory(prefix="simufish-grounding-") as directory:
        output = Path(directory) / "result.json"
        env = {
            **os.environ,
            "SIMUFISH_GROUNDING_MODE": "replay_only",
            "SIMUFISH_LLM_MODE": "replay_only",
            "SIMUFISH_GROUNDING_OUTPUT": str(output),
        }
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "tests/integration/test_grounding_evals.py",
                "-q",
                "-s",
            ],
            env=env,
            check=False,
        )
        if completed.returncode:
            return completed.returncode
        if not output.is_file():
            print("Grounding gate produced no result; skipped probes cannot pass.", file=sys.stderr)
            return 1
        result = json.loads(output.read_text())
        metrics = score(result, json.loads(REVIEWS.read_text()))
        if requested := os.environ.get("SIMUFISH_GROUNDING_OUTPUT"):
            Path(requested).write_text(json.dumps(result, indent=2) + "\n")
            Path(requested + ".metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
        print(json.dumps(metrics, sort_keys=True))
        return 0 if metrics["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
