"""Add visit reminder settings and user visit/reminder timestamps."""

import sqlalchemy as sa
from alembic import op

revision = "0012_visit_reminders"
down_revision = "0011_marketing_links"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "visit_reminder_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("inactivity_days", sa.Integer(), server_default="45", nullable=False),
        sa.Column("send_time", sa.Time(), server_default="13:00:00", nullable=False),
        sa.Column("last_run_date", sa.Date(), nullable=True),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("entities", sa.JSON(), nullable=True),
        sa.Column("image_file_id", sa.String(500), nullable=True),
        sa.CheckConstraint("id = 1", name="singleton"),
    )
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(
            sa.Column("last_visit_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "last_visit_reminder_at", sa.DateTime(timezone=True), nullable=True
            )
        )


def downgrade():
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("last_visit_reminder_at")
        batch_op.drop_column("last_visit_at")
    op.drop_table("visit_reminder_settings")
