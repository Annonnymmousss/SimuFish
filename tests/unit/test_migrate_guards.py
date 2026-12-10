"""scripts/migrate.py refuses a database newer than this build."""

from typing import Any, cast

import pytest
from alembic.script import ScriptDirectory
from scripts.migrate import SchemaAheadError, alembic_config, plan


class FakeConn:
    def __init__(self, revisions):
        self.revisions = revisions

    def execute(self, sql, *_):
        class Result:
            def __init__(self, rows):
                self.rows = rows

            def fetchone(self):
                return self.rows[0]

            def __iter__(self):
                return iter(self.rows)

        if "to_regclass" in sql:
            return Result([(self.revisions is not None,)])
        return Result([(r,) for r in self.revisions])


def fake(revisions):
    return cast(Any, FakeConn(revisions))


@pytest.fixture(scope="module")
def script():
    return ScriptDirectory.from_config(alembic_config())


def test_an_empty_database_is_pending(script):
    current, heads = plan(fake(None), script)
    assert current == set() and heads == set(script.get_heads())


def test_a_database_at_head_is_not_pending(script):
    heads = set(script.get_heads())
    assert plan(fake(sorted(heads)), script) == (heads, heads)


def test_an_unknown_revision_is_refused_not_downgraded(script):
    with pytest.raises(SchemaAheadError, match="9999_future"):
        plan(fake(["9999_future"]), script)
