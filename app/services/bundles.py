"""Run bundles: one finished run as one portable JSON document.

A bundle is everything the application keeps about a run: the referee's world
state and receipts, the stream, memories and their links, beliefs, core
memory, reports, the token ledger and tool calls. It also includes the world
and scenario the run was built from, and LangGraph's checkpoints for the run's
thread, so time travel and the inspectors still work after an import. It is
how a demo ships pre-run data, and how a run moves between machines without
replaying a single model call.

The format is deliberately the database's own rows rather than a curated
schema. A curated schema would need updating with every new table and would
lose the next field someone forgets. The cost is that a bundle is tied to a
schema revision. Import refuses a different one rather than guessing at a
translation: re-export from a database at the same revision instead.

Imports are untrusted input. Every table and column must be one this build
knows. Every row must belong to the bundle's run, and checkpoints must belong
to its thread. Nothing is ever executed: rows are bound as parameters. The
whole import is one transaction, and an existing run is a conflict, never an
overwrite.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Table, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.errors import ConflictError, DomainValidationError, NotFoundError
from app.infra import models as _models  # noqa: F401  (registers the tables)
from app.infra.db import Base, Database

BUNDLE_FORMAT = "simufish.run-bundle"
BUNDLE_VERSION = 1

#: Rows owned by the run itself, in foreign-key order (parents first).
RUN_TABLES: tuple[str, ...] = (
    "referee_runs",
    "referee_rounds",
    "referee_balances",
    "referee_entries",
    "managed_runs",
    "simulation_executions",
    "simulation_rounds",
    "run_stream",
    "run_memory_seeds",
    "memories",
    "agent_core_memory",
    "beliefs",
    "belief_events",
    "token_ledger",
    "tool_calls",
    "analysis_reports",
)
#: Reached through the run's memories rather than a run_id column.
LINK_TABLE = "memory_links"
#: Shared context: inserted when missing, never overwritten.
CONTEXT_TABLES: tuple[str, ...] = ("scenarios", "worlds")
#: LangGraph's own tables, keyed by thread rather than run.
CHECKPOINT_TABLES: tuple[str, ...] = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
#: Their primary keys (after thread_id), for a deterministic export order.
_CHECKPOINT_ORDER: dict[str, str] = {
    "checkpoints": "checkpoint_ns, checkpoint_id",
    "checkpoint_blobs": "checkpoint_ns, channel, version",
    "checkpoint_writes": "checkpoint_ns, checkpoint_id, task_id, idx",
}

#: A run still executing has no consistent snapshot, and an imported one would
#: be relaunched by `resume_interrupted`. Only settled runs travel.
SETTLED: frozenset[str] = frozenset({"completed", "stopped", "cancelled", "paused"})


def thread_id(run_id: uuid.UUID) -> str:
    return f"simulation:{run_id}"


def _table(name: str) -> Table:
    return Base.metadata.tables[name]


# ---------------------------------------------------------------- encoding


def _encode(value: Any) -> Any:
    """Plain JSON for a database value; non-JSON types are tagged or stringified."""
    if isinstance(value, uuid.UUID | Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, bytes | bytearray | memoryview):
        return {"$b64": base64.b64encode(bytes(value)).decode()}
    if hasattr(value, "to_list"):  # pgvector Vector / HalfVector
        return [float(x) for x in value.to_list()]
    if isinstance(value, Mapping):
        return {str(k): _encode(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_encode(v) for v in value]
    return value


def _decode_bytes(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {"$b64"}:
        return base64.b64decode(value["$b64"])
    return value


def _decode_column(table: Table, column: str, value: Any) -> Any:
    """A JSON value back into what the column's SQLAlchemy type binds."""
    if value is None:
        return None
    kind = type(table.c[column].type).__name__
    if kind in {"UUID", "Uuid"}:
        return uuid.UUID(str(value))
    if kind == "DateTime":
        return datetime.fromisoformat(value)
    if kind == "Date":
        return date.fromisoformat(value)
    if kind == "Numeric" and getattr(table.c[column].type, "asdecimal", True):
        return Decimal(str(value))
    if kind == "LargeBinary":
        return _decode_bytes(value)
    return value


# ------------------------------------------------------------------ export


def _status(tables: Mapping[str, Any]) -> str | None:
    executions = tables.get("simulation_executions") or []
    if len(executions) != 1 or not isinstance(executions[0].get("record"), dict):
        return None
    status = executions[0]["record"].get("status")
    return status if isinstance(status, str) else None


async def _rows(conn: AsyncConnection, table: Table, where: Any) -> list[dict[str, Any]]:
    # Primary-key order: the same run always exports byte-identical rows.
    result = await conn.execute(select(table).where(where).order_by(*table.primary_key.columns))
    return [{k: _encode(v) for k, v in row._mapping.items()} for row in result]


async def _checkpoint_rows(conn: AsyncConnection, name: str, thread: str) -> list[dict[str, Any]]:
    result = await conn.execute(
        text(f"SELECT * FROM {name} WHERE thread_id = :thread ORDER BY {_CHECKPOINT_ORDER[name]}"),
        {"thread": thread},
    )
    return [{k: _encode(v) for k, v in row._mapping.items()} for row in result]


async def _schema_revision(conn: AsyncConnection) -> str | None:
    result = await conn.execute(text("SELECT version_num FROM alembic_version"))
    return result.scalar_one_or_none()


class BundleService:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def export(self, run_id: uuid.UUID, *, checkpoints: bool = True) -> dict[str, Any]:
        async with self.db.engine.connect() as conn:
            runs = await _rows(
                conn, _table("referee_runs"), _table("referee_runs").c.run_id == run_id
            )
            if not runs:
                raise NotFoundError("Run not found.")
            tables: dict[str, list[dict[str, Any]]] = {"referee_runs": runs}
            for name in RUN_TABLES[1:]:
                table = _table(name)
                tables[name] = await _rows(conn, table, table.c.run_id == run_id)
            status = _status(tables)
            if status not in SETTLED:
                raise ConflictError(f"Run is {status}; export it once it has finished or paused.")
            memory_ids = [uuid.UUID(m["id"]) for m in tables["memories"]]
            links = _table(LINK_TABLE)
            tables[LINK_TABLE] = (
                await _rows(conn, links, links.c.source_id.in_(memory_ids)) if memory_ids else []
            )
            world_id = runs[0]["config"]["world"]["id"]
            worlds = await _rows(conn, _table("worlds"), _table("worlds").c.id == world_id)
            scenario_ids = {w["scenario_id"] for w in worlds}
            scenarios = (
                await _rows(conn, _table("scenarios"), _table("scenarios").c.id.in_(scenario_ids))
                if scenario_ids
                else []
            )
            context = {"scenarios": scenarios, "worlds": worlds}
            saved: dict[str, list[dict[str, Any]]] = {}
            if checkpoints:
                for name in CHECKPOINT_TABLES:
                    saved[name] = await _checkpoint_rows(conn, name, thread_id(run_id))
            revision = await _schema_revision(conn)
        return {
            "format": BUNDLE_FORMAT,
            "version": BUNDLE_VERSION,
            "schema_revision": revision,
            "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "run_id": str(run_id),
            "context": context,
            "tables": tables,
            "checkpoints": saved,
        }

    # -------------------------------------------------------------- import

    async def import_(self, bundle: Mapping[str, Any]) -> uuid.UUID:
        run_id = self._validate(bundle)
        async with self.db.engine.begin() as conn:
            if bundle["schema_revision"] != await _schema_revision(conn):
                raise ConflictError(
                    f"Bundle schema {bundle['schema_revision']} does not match this database "
                    f"({await _schema_revision(conn)}). Export again from a database at the "
                    "same revision."
                )
            exists = await conn.execute(
                select(_table("referee_runs").c.run_id).where(
                    _table("referee_runs").c.run_id == run_id
                )
            )
            if exists.first() is not None:
                raise ConflictError("A run with this id already exists; delete it first.")
            for name in CONTEXT_TABLES:
                await self._insert(conn, name, bundle["context"].get(name, []), skip_existing=True)
            tables = bundle["tables"]
            for name in RUN_TABLES:
                rows = tables.get(name, [])
                if name == "memories":
                    # Self-referencing: insert unlinked, then restore supersession.
                    pointers = [(r["id"], r.get("superseded_by")) for r in rows]
                    rows = [{**r, "superseded_by": None} for r in rows]
                    await self._insert(conn, name, rows)
                    memories = _table("memories")
                    for memory_id, target in pointers:
                        if target is not None:
                            await conn.execute(
                                memories.update()
                                .where(memories.c.id == uuid.UUID(memory_id))
                                .values(superseded_by=uuid.UUID(target))
                            )
                    continue
                await self._insert(conn, name, rows)
            await self._insert(conn, LINK_TABLE, tables.get(LINK_TABLE, []))
            for name in CHECKPOINT_TABLES:
                rows = bundle.get("checkpoints", {}).get(name, [])
                if rows:
                    await self._insert_checkpoints(conn, name, rows)
        return run_id

    def _validate(self, bundle: Mapping[str, Any]) -> uuid.UUID:
        def fail(reason: str) -> DomainValidationError:
            return DomainValidationError(f"Invalid run bundle: {reason}")

        if not isinstance(bundle, Mapping):
            raise fail("expected a JSON object")
        if bundle.get("format") != BUNDLE_FORMAT or bundle.get("version") != BUNDLE_VERSION:
            raise fail(f"expected {BUNDLE_FORMAT} version {BUNDLE_VERSION}")
        try:
            run_id = uuid.UUID(str(bundle["run_id"]))
        except (KeyError, ValueError) as error:
            raise fail("run_id is missing or malformed") from error
        tables, context = bundle.get("tables"), bundle.get("context", {})
        saved = bundle.get("checkpoints", {})
        if not isinstance(tables, dict) or not isinstance(context, dict):
            raise fail("tables and context must be objects")
        if not isinstance(saved, dict):
            raise fail("checkpoints must be an object")
        allowed = {*RUN_TABLES, LINK_TABLE}
        if unknown := set(tables) - allowed:
            raise fail(f"unknown tables {sorted(unknown)}")
        if unknown := set(context) - set(CONTEXT_TABLES):
            raise fail(f"unknown context tables {sorted(unknown)}")
        if unknown := set(saved) - set(CHECKPOINT_TABLES):
            raise fail(f"unknown checkpoint tables {sorted(unknown)}")
        for name, rows in (*tables.items(), *context.items()):
            self._check_rows(name, rows, fail)
            if name in RUN_TABLES and any(str(r.get("run_id")) != str(run_id) for r in rows):
                raise fail(f"{name} has rows from another run")
        if not tables.get("referee_runs"):
            raise fail("the run's referee_runs row is missing")
        if (status := _status(tables)) not in SETTLED:
            raise fail(f"the run is {status}; only finished or paused runs can be imported")
        memory_ids = {str(m.get("id")) for m in tables.get("memories", [])}
        if any(str(link.get("source_id")) not in memory_ids for link in tables.get(LINK_TABLE, [])):
            raise fail("memory_links reference memories outside the bundle")
        for name, rows in saved.items():
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                raise fail(f"{name} must be a list of rows")
            if any(r.get("thread_id") != thread_id(run_id) for r in rows):
                raise fail(f"{name} has checkpoints from another thread")
        return run_id

    @staticmethod
    def _check_rows(name: str, rows: Any, fail: Any) -> None:
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise fail(f"{name} must be a list of rows")
        columns = set(_table(name).c.keys())
        for row in rows:
            if unknown := set(row) - columns:
                raise fail(f"{name} has unknown columns {sorted(unknown)}")

    @staticmethod
    async def _insert(
        conn: AsyncConnection,
        name: str,
        rows: Sequence[Mapping[str, Any]],
        *,
        skip_existing: bool = False,
    ) -> None:
        if not rows:
            return
        table = _table(name)
        decoded = [{k: _decode_column(table, k, v) for k, v in row.items()} for row in rows]
        if skip_existing:
            from sqlalchemy.dialects.postgresql import insert

            await conn.execute(insert(table).on_conflict_do_nothing(), decoded)
            return
        await conn.execute(table.insert(), decoded)

    @staticmethod
    async def _insert_checkpoints(
        conn: AsyncConnection, name: str, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        result = await conn.execute(
            text(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :name"
            ),
            {"name": name},
        )
        types: dict[str, str] = {str(row[0]): str(row[1]) for row in result}
        for row in rows:
            if unknown := set(row) - set(types):
                raise DomainValidationError(
                    f"Invalid run bundle: {name} has unknown columns {sorted(unknown)}"
                )
        keys = sorted(rows[0])
        # Reads decode jsonb to Python objects; a textual insert must send JSON
        # text and say so, or the driver cannot pick the parameter's type.
        json_columns = {k for k in keys if types[k] in {"json", "jsonb"}}

        def value(key: str) -> str:
            return f"CAST(:{key} AS {types[key]})" if key in json_columns else f":{key}"

        def bind(row: Mapping[str, Any], key: str) -> Any:
            raw = row.get(key)
            if key in json_columns:
                return None if raw is None else json.dumps(raw)
            return _decode_bytes(raw)

        columns = ", ".join(f'"{k}"' for k in keys)
        statement = text(
            f"INSERT INTO {name} ({columns}) VALUES ({', '.join(value(k) for k in keys)})"
        )
        await conn.execute(statement, [{k: bind(r, k) for k in keys} for r in rows])
