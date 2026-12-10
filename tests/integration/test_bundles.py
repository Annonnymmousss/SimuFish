"""Run bundles: export, import into an empty database, and refuse bad input."""

import copy
from typing import Any, cast

import pytest
from app.core.errors import ConflictError, DomainValidationError
from app.domain.halting import HaltingConfig
from app.infra.models import RefereeRunRow
from app.services.bundles import BundleService
from sqlalchemy import delete, text

from tests.integration.test_run_controls import add_world, env, manager  # noqa: F401
from tests.unit.test_referee import RUN_ID, config

pytestmark = pytest.mark.integration


@pytest.fixture
async def exported(env):  # noqa: F811
    db = env[0]
    await add_world(db)
    service = manager(env)
    await service.register(config(), halting=HaltingConfig(max_rounds=3, convergence=False))
    await service.work(RUN_ID)
    await service.close()
    return db, await BundleService(db).export(RUN_ID)


async def wipe(db):
    async with db.engine.begin() as conn:
        await conn.execute(delete(RefereeRunRow).where(RefereeRunRow.run_id == RUN_ID))
        for table in ("token_ledger", "memories", "run_memory_seeds", "tool_calls"):
            await conn.execute(text(f"DELETE FROM {table} WHERE run_id = :r"), {"r": RUN_ID})
        await conn.execute(
            text("DELETE FROM checkpoints WHERE thread_id = :t"), {"t": f"simulation:{RUN_ID}"}
        )
        await conn.execute(
            text("DELETE FROM checkpoint_blobs WHERE thread_id = :t"),
            {"t": f"simulation:{RUN_ID}"},
        )
        await conn.execute(
            text("DELETE FROM checkpoint_writes WHERE thread_id = :t"),
            {"t": f"simulation:{RUN_ID}"},
        )


def comparable(bundle):
    return {k: v for k, v in bundle.items() if k != "exported_at"}


async def test_a_run_survives_export_wipe_and_import_unchanged(env, exported):  # noqa: F811
    db, bundle = exported
    assert bundle["tables"]["simulation_rounds"] and bundle["checkpoints"]["checkpoints"]
    await wipe(db)
    assert await BundleService(db).import_(bundle) == RUN_ID
    again = await BundleService(db).export(RUN_ID)
    assert comparable(again) == comparable(bundle)
    # And the application reads it like any other run.
    report = await manager(env).report(RUN_ID)
    assert report.execution.status == "completed" and report.final_state.round_number == 3


async def test_importing_an_existing_run_is_a_conflict(exported):
    db, bundle = exported
    with pytest.raises(ConflictError):
        await BundleService(db).import_(bundle)


@pytest.mark.parametrize(
    "tamper, message",
    [
        (lambda b: b.update(format="something-else"), "expected"),
        (lambda b: b["tables"].update(llm_cache=[]), "unknown tables"),
        (lambda b: b["tables"]["memories"].append({"run_id": "x", "id": "y"}), "another run"),
        (lambda b: b["tables"]["run_stream"][0].update(evil=1), "unknown columns"),
        (
            lambda b: b["checkpoints"]["checkpoints"][0].update(thread_id="simulation:other"),
            "another thread",
        ),
        (
            lambda b: b["tables"]["simulation_executions"][0]["record"].update(status="running"),
            "only finished or paused",
        ),
    ],
)
async def test_untrusted_bundles_are_rejected_before_anything_is_written(exported, tamper, message):
    db, bundle = exported
    await wipe(db)
    bad = copy.deepcopy(bundle)
    tamper(bad)
    with pytest.raises(DomainValidationError, match=message):
        await BundleService(db).import_(bad)
    async with db.session() as session:
        assert await session.get(RefereeRunRow, RUN_ID) is None


async def test_a_json_document_that_is_not_an_object_is_refused(exported):
    # make demo once fed a scene script (a JSON list) to the importer: it must
    # be a validation error, not an AttributeError from deep inside.
    db, _ = exported
    with pytest.raises(DomainValidationError, match="expected a JSON object"):
        await BundleService(db).import_(cast(Any, [{"narration": "not a run"}]))


async def test_a_schema_mismatch_is_refused(exported):
    db, bundle = exported
    await wipe(db)
    with pytest.raises(ConflictError, match="does not match"):
        await BundleService(db).import_({**bundle, "schema_revision": "0001"})


async def test_running_runs_are_not_exported(env):  # noqa: F811
    db = env[0]
    service = manager(env)
    await service.register(config(), halting=HaltingConfig(max_rounds=3, convergence=False))
    with pytest.raises(ConflictError, match="running"):
        await BundleService(db).export(RUN_ID)
