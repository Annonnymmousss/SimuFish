"""Store the whole tool-call envelope, so a replay reproduces the original.

Revision ID: 0009
Revises: 0008
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tool_calls", sa.Column("message", sa.Text(), nullable=True))
    op.add_column(
        "tool_calls",
        sa.Column("retryable", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("tool_calls", "retryable")
    op.drop_column("tool_calls", "message")
