"""Add marketing referral links, visits, and user attribution."""

import sqlalchemy as sa
from alembic import op

revision = "0011_marketing_links"
down_revision = "0010_birthday_send_time"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "marketing_links",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_marketing_links_code", "marketing_links", ["code"], unique=True)

    op.create_table(
        "marketing_visits",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "link_id",
            sa.Integer(),
            sa.ForeignKey("marketing_links.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("clicks_count", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "was_registered_on_first_visit",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column(
            "first_visited_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "last_visited_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "link_id", "telegram_id", name="uq_marketing_visit_link_user"
        ),
    )
    op.create_index("ix_marketing_visits_link_id", "marketing_visits", ["link_id"])
    op.create_index(
        "ix_marketing_visits_telegram_id", "marketing_visits", ["telegram_id"]
    )

    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("marketing_link_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_users_marketing_link_id",
            "marketing_links",
            ["marketing_link_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_users_marketing_link_id", ["marketing_link_id"])


def downgrade():
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_index("ix_users_marketing_link_id")
        batch_op.drop_constraint("fk_users_marketing_link_id", type_="foreignkey")
        batch_op.drop_column("marketing_link_id")

    op.drop_index("ix_marketing_visits_telegram_id", table_name="marketing_visits")
    op.drop_index("ix_marketing_visits_link_id", table_name="marketing_visits")
    op.drop_table("marketing_visits")

    op.drop_index("ix_marketing_links_code", table_name="marketing_links")
    op.drop_table("marketing_links")
