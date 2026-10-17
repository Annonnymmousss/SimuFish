"""Record which prompt version produced each call.

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("token_ledger", sa.Column("prompt_version", sa.String(length=128), nullable=True))
    op.create_index(
        "ix_token_ledger_prompt_version", "token_ledger", ["prompt_version"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_token_ledger_prompt_version", table_name="token_ledger")
    op.drop_column("token_ledger", "prompt_version")
