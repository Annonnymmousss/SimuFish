"""Frozen provenance for new managed runs; historical inputs remain unknown."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("managed_runs", sa.Column("config", postgresql.JSONB(), nullable=True))
    op.add_column("managed_runs", sa.Column("config_hash", sa.String(64), nullable=True))
    op.create_check_constraint(
        "provenance_pair",
        "managed_runs",
        "(config IS NULL AND config_hash IS NULL) OR "
        "(config IS NOT NULL AND config_hash IS NOT NULL AND length(config_hash) = 64)",
    )


def downgrade() -> None:
    op.drop_constraint("provenance_pair", "managed_runs", type_="check")
    op.drop_column("managed_runs", "config_hash")
    op.drop_column("managed_runs", "config")
