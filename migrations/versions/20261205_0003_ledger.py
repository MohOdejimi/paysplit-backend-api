"""ledger_accounts, journal_entries, postings + append-only/balance triggers

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-05
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.db.ledger_ddl import POSTGRES_DROP_FUNCTIONS, statements_for

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
NON_NEGATIVE = "'beneficiary_payable', 'fees', 'salary', 'wallet'"


def upgrade() -> None:
    op.create_table(
        "ledger_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(160), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=True),
        sa.Column("type", sa.String(30), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("ref_id", sa.Uuid(), nullable=True),
        sa.Column("balance", sa.BigInteger(), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.CheckConstraint(f"balance >= 0 OR type NOT IN ({NON_NEGATIVE})",
                           name=op.f("ck_ledger_accounts_balance_non_negative")),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], name=op.f("fk_ledger_accounts_owner_user_id_users"),
                                ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ledger_accounts")),
        sa.UniqueConstraint("code", name=op.f("uq_ledger_accounts_code")),
        sa.UniqueConstraint("id", "currency", name="uq_ledger_accounts_id_currency"),
    )
    op.create_index(op.f("ix_ledger_accounts_owner_user_id"), "ledger_accounts", ["owner_user_id"])
    op.create_index(op.f("ix_ledger_accounts_ref_id"), "ledger_accounts", ["ref_id"])

    op.create_table(
        "journal_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(160), nullable=False),
        sa.Column("type", sa.String(30), nullable=False),
        sa.Column("description", sa.String(255), nullable=True),
        sa.Column("split_execution_id", sa.Uuid(), nullable=True),
        sa.Column("reverses_entry_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.ForeignKeyConstraint(["reverses_entry_id"], ["journal_entries.id"],
                                name=op.f("fk_journal_entries_reverses_entry_id_journal_entries"),
                                ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_journal_entries")),
        sa.UniqueConstraint("reference", name=op.f("uq_journal_entries_reference")),
        sa.UniqueConstraint("reverses_entry_id", name=op.f("uq_journal_entries_reverses_entry_id")),
    )
    op.create_index(op.f("ix_journal_entries_type"), "journal_entries", ["type"])
    op.create_index(op.f("ix_journal_entries_split_execution_id"), "journal_entries", ["split_execution_id"])
    op.create_index(op.f("ix_journal_entries_created_at"), "journal_entries", ["created_at"])

    op.create_table(
        "postings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.CheckConstraint("amount <> 0", name=op.f("ck_postings_amount_non_zero")),
        sa.ForeignKeyConstraint(["entry_id"], ["journal_entries.id"],
                                name=op.f("fk_postings_entry_id_journal_entries"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["account_id", "currency"], ["ledger_accounts.id", "ledger_accounts.currency"],
                                name="fk_postings_account_currency_ledger_accounts", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_postings")),
    )
    op.create_index(op.f("ix_postings_entry_id"), "postings", ["entry_id"])
    op.create_index(op.f("ix_postings_account_id"), "postings", ["account_id"])

    for statement in statements_for(op.get_bind().dialect.name):
        op.execute(statement)


def downgrade() -> None:
    op.drop_table("postings")
    op.drop_table("journal_entries")
    op.drop_table("ledger_accounts")
    if op.get_bind().dialect.name == "postgresql":
        for statement in POSTGRES_DROP_FUNCTIONS:
            op.execute(statement)
