"""Allow `kind='summary'`: compacted memories that stand in for a window of rounds.

Compaction (7.2) summarises rounds older than a window into one memory and keeps
the originals, linked. That summary is not an observation — nothing observed it —
and not a reflection, because a reflection is a *conclusion* drawn from memories
while a summary is a compression of them. Conflating the two would make the
reflection metrics meaningless: "insights per reflection" would count
compressions, and the depth cap would apply to bookkeeping.

So it is its own kind, which means widening a CHECK constraint. Done as its own
migration rather than edited into `0011` because `0011` is applied: a check
constraint rewritten in place is a migration that silently does nothing on any
database that already ran it.

Revision ID: 0014
Revises: 0013
"""

from __future__ import annotations

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

_KINDS_WITH_SUMMARY = "('observation', 'reflection', 'belief', 'semantic', 'summary')"
_KINDS_BEFORE = "('observation', 'reflection', 'belief', 'semantic')"


def upgrade() -> None:
    # The bare name: Alembic applies the project's `ck_%(table_name)s_%(constraint_name)s`
    # convention, so passing the expanded name gets it prefixed twice.
    op.drop_constraint("kind_is_known", "memories", type_="check")
    op.create_check_constraint("kind_is_known", "memories", f"kind IN {_KINDS_WITH_SUMMARY}")


def downgrade() -> None:
    # Any summary rows have to go first, or the narrower constraint cannot be
    # created. Deleting them is safe in a way deleting an observation would not
    # be: a summary is derived, and compaction can produce it again from the
    # originals, which it never removes.
    op.execute("DELETE FROM memories WHERE kind = 'summary'")
    # The bare name: Alembic applies the project's `ck_%(table_name)s_%(constraint_name)s`
    # convention, so passing the expanded name gets it prefixed twice.
    op.drop_constraint("kind_is_known", "memories", type_="check")
    op.create_check_constraint("kind_is_known", "memories", f"kind IN {_KINDS_BEFORE}")
