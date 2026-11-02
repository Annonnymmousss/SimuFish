"""Index the self-reference, so deleting a run is not quadratic.

`memories.superseded_by` points at another row of `memories` — that is what makes
revision a chain rather than a deletion. A foreign key is enforced in both
directions, so every row deleted makes Postgres ask "does anything still point at
this?", and with no index on the referencing column each of those questions is a
scan of the whole table.

Found by `make load-test`, which is the point of having one: the 50k corpus wrote
in 18.6 s and then sat for over ninety seconds trying to delete itself. Measured
on this schema, cleanly, both ways:

| rows   | DELETE without the index | with it | ratio |
|--------|-------------------------:|--------:|------:|
| 5,000  | 0.35 s                   | 21.7 ms | 16x   |
| 20,000 | 11.14 s                  | 83.7 ms | 133x  |

Four times the rows cost thirty-two times the time, which is the quadratic shape
showing itself; with the index the same work is linear. At 50k rows the untreated
case extrapolates to the minute and a half actually observed.

**Partial, on `superseded_by IS NOT NULL`.** Most memories are never superseded,
so the index covers a minority of rows and stays small. The foreign-key check
looks for `superseded_by = <id>`, which implies the column is not null, so the
planner can prove the partial index applies — verified by measurement rather than
assumed, since it is the kind of thing that silently does not happen.

This matters beyond a benchmark's tidy-up: deleting a run is an ordinary
operation — a cancelled experiment, a cleanup, a subject exercising a deletion
request — and an operation that takes a minute and a half per 50k rows is one
that gets a timeout wrapped around it instead of an index.

Revision ID: 0013
Revises: 0012
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_memories_superseded_by",
        "memories",
        ["superseded_by"],
        unique=False,
        postgresql_where=sa.text("superseded_by IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_memories_superseded_by", table_name="memories")
