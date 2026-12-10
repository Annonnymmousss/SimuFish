"""Bring the schema to head: Alembic, then LangGraph's checkpoint tables.

The one migration path, used by `make migrate` and by the container on boot.
Three guards, because "migrate on boot" goes wrong in three ways:

* **Concurrent boots.** Two replicas starting together would both run the
  same `ALTER TABLE`. A Postgres advisory lock serialises them; the second
  finds the schema already at head and does nothing.
* **A database newer than the code.** Rolling back a deploy leaves the
  database at a revision this build has never heard of. Alembic would fail
  with an obscure error, and a downgrade on boot would destroy data. This
  refuses to start, naming both revisions.
* **Opting out.** A production deploy may run migrations as a release step
  instead (`SIMUFISH_MIGRATE_ON_BOOT=false` in the entrypoint).

Usage: `python -m scripts.migrate` (add `--check` to only report).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from app.agents.graph.checkpointer import psycopg_dsn, setup_checkpointer
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger

_log = get_logger("scripts.migrate")

#: Arbitrary but fixed: every SimuFish process contends for the same lock.
MIGRATION_LOCK = 0x51_4D_55_46  # "SMUF"
ROOT = Path(__file__).resolve().parents[1]


class SchemaAheadError(RuntimeError):
    """The database carries a revision this build does not know."""


def alembic_config() -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    return config


def current_revisions(conn: psycopg.Connection) -> set[str]:
    exists = conn.execute("SELECT to_regclass('public.alembic_version') IS NOT NULL").fetchone()
    if not exists or not exists[0]:
        return set()
    return {row[0] for row in conn.execute("SELECT version_num FROM alembic_version")}


def _known(script: ScriptDirectory, revision: str) -> bool:
    try:
        return script.get_revision(revision) is not None
    except CommandError:  # Alembic raises rather than returning None
        return False


def plan(conn: psycopg.Connection, script: ScriptDirectory) -> tuple[set[str], set[str]]:
    """(current, heads); raises if the database is ahead of this build."""
    current, heads = current_revisions(conn), set(script.get_heads())
    unknown = {rev for rev in current if not _known(script, rev)}
    if unknown:
        raise SchemaAheadError(
            f"database is at revision {sorted(unknown)}, which this build does not contain "
            f"(its head is {sorted(heads)}). Deploy a build that includes it; "
            "this process will not downgrade on boot."
        )
    return current, heads


def migrate(settings: Settings, *, check: bool = False) -> bool:
    """Returns True when the schema was (or, with check, would be) changed."""
    config = alembic_config()
    script = ScriptDirectory.from_config(config)
    with psycopg.connect(psycopg_dsn(settings.database_url), autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK,))
        try:
            current, heads = plan(conn, script)
            pending = current != heads
            _log.info("migrate.plan", current=sorted(current), head=sorted(heads), pending=pending)
            if check:
                return pending
            if pending:
                command.upgrade(config, "head")
            # Idempotent; cheap when the tables exist.
            asyncio.run(setup_checkpointer(settings))
            _log.info("migrate.done", applied=pending)
            return pending
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK,))


def cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="report pending; exit 1 if any")
    args = parser.parse_args()
    settings = get_settings()
    configure_logging(settings)
    try:
        pending = migrate(settings, check=args.check)
    except SchemaAheadError as error:
        _log.error("migrate.refused", reason=str(error))
        sys.exit(2)
    if args.check and pending:
        sys.exit(1)


if __name__ == "__main__":
    cli()
