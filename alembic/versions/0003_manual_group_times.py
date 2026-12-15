"""Separate manually adjusted group intervals from the standard activity slots."""

import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "defense_slots",
        sa.Column("is_custom", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("defense_slots", "is_custom")
