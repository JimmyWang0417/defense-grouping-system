"""Add teacher reschedule requests.

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002"
down_revision: str = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reschedule_requests",
        sa.Column(
            "panel_assignment_id",
            sa.Uuid(),
            sa.ForeignKey("panel_assignments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "requester_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "requested_slot_id",
            sa.Uuid(),
            sa.ForeignKey("defense_slots.id", ondelete="SET NULL"),
        ),
        sa.Column("original_slot_label", sa.String(80), nullable=False),
        sa.Column("requested_slot_label", sa.String(80), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "approved",
                "rejected",
                "applied",
                "superseded",
                name="reschedule_status",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "reviewer_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("review_note", sa.String(500)),
        sa.Column(
            "draft_plan_id",
            sa.Uuid(),
            sa.ForeignKey("schedule_plans.id", ondelete="SET NULL"),
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reschedule_requests")),
    )
    for name in ("panel_assignment_id", "requester_id", "draft_plan_id"):
        op.create_index(op.f(f"ix_reschedule_requests_{name}"), "reschedule_requests", [name])


def downgrade() -> None:
    op.drop_table("reschedule_requests")
