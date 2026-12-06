"""salary_accounts, incoming_payments, users.timezone, webhook_events payload/processing

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-05
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("users", sa.Column("timezone", sa.String(64), server_default="Africa/Lagos", nullable=False))
    with op.batch_alter_table("webhook_events") as batch:
        batch.add_column(sa.Column("payload", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("processed_at", TS, nullable=True))
        batch.add_column(sa.Column("error", sa.String(255), nullable=True))

    op.create_table(
        "salary_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("provider_account_ref", sa.String(64), nullable=False),
        sa.Column("provider_order_ref", sa.String(64), nullable=True),
        sa.Column("account_number", sa.String(20), nullable=True),
        sa.Column("account_name", sa.String(200), nullable=True),
        sa.Column("bank_name", sa.String(100), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("failure_reason", sa.String(255), nullable=True),
        sa.Column("activated_at", TS, nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_salary_accounts_user_id_users"),
                                ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_salary_accounts")),
        sa.UniqueConstraint("user_id", name=op.f("uq_salary_accounts_user_id")),
        sa.UniqueConstraint("provider_account_ref", name=op.f("uq_salary_accounts_provider_account_ref")),
    )
    op.create_index(op.f("ix_salary_accounts_account_number"), "salary_accounts", ["account_number"])
    op.create_index(op.f("ix_salary_accounts_provider_order_ref"), "salary_accounts", ["provider_order_ref"])

    op.create_table(
        "incoming_payments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("salary_account_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("provider_transaction_id", sa.String(64), nullable=False),
        sa.Column("provider_reference", sa.String(100), nullable=True),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("payer_name", sa.String(200), nullable=True),
        sa.Column("narration", sa.String(255), nullable=True),
        sa.Column("journal_entry_id", sa.Uuid(), nullable=False),
        sa.Column("raw_event_id", sa.Uuid(), nullable=True),
        sa.Column("confirmed_at", TS, nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_incoming_payments_user_id_users"),
                                ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["salary_account_id"], ["salary_accounts.id"],
                                name=op.f("fk_incoming_payments_salary_account_id_salary_accounts"),
                                ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["journal_entry_id"], ["journal_entries.id"],
                                name=op.f("fk_incoming_payments_journal_entry_id_journal_entries"),
                                ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["raw_event_id"], ["webhook_events.id"],
                                name=op.f("fk_incoming_payments_raw_event_id_webhook_events"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_incoming_payments")),
        sa.UniqueConstraint("provider", "provider_transaction_id", name="uq_incoming_payments_provider_transaction"),
    )
    op.create_index(op.f("ix_incoming_payments_user_id"), "incoming_payments", ["user_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_incoming_payments_user_id"), table_name="incoming_payments")
    op.drop_table("incoming_payments")
    op.drop_index(op.f("ix_salary_accounts_provider_order_ref"), table_name="salary_accounts")
    op.drop_index(op.f("ix_salary_accounts_account_number"), table_name="salary_accounts")
    op.drop_table("salary_accounts")
    with op.batch_alter_table("webhook_events") as batch:
        batch.drop_column("error")
        batch.drop_column("processed_at")
        batch.drop_column("payload")
    op.drop_column("users", "timezone")
