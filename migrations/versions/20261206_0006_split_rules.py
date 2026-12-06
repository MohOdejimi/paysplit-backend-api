"""split_rules

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-06
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
ACTIVE = sa.text("deleted_at IS NULL")


def upgrade() -> None:
    op.create_table(
        "split_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("destination_type", sa.String(20), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=False),
        sa.Column("method", sa.String(20), nullable=False),
        sa.Column("fixed_amount", sa.BigInteger(), nullable=True),
        sa.Column("percentage_bps", sa.Integer(), nullable=True),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.Column("deleted_at", TS, nullable=True),
        sa.CheckConstraint(
            "(method = 'fixed' AND fixed_amount > 0 AND percentage_bps IS NULL) OR "
            "(method = 'percentage' AND percentage_bps > 0 AND percentage_bps <= 10000 AND fixed_amount IS NULL)",
            name=op.f("ck_split_rules_method_value")),
        sa.CheckConstraint("priority BETWEEN 1 AND 10", name=op.f("ck_split_rules_priority_range")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_split_rules_user_id_users"),
                                ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_split_rules")),
    )
    op.create_index(op.f("ix_split_rules_user_id"), "split_rules", ["user_id"])
    op.create_index("uq_split_rules_destination_active", "split_rules", ["destination_type", "destination_id"],
                    unique=True, postgresql_where=ACTIVE, sqlite_where=ACTIVE)


def downgrade() -> None:
    op.drop_index("uq_split_rules_destination_active", table_name="split_rules")
    op.drop_index(op.f("ix_split_rules_user_id"), table_name="split_rules")
    op.drop_table("split_rules")
