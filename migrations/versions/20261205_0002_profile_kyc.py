"""profile salary day, kyc_verifications, webhook_events

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("users", sa.Column("expected_salary_day", sa.Integer(), nullable=True))

    op.create_table(
        "kyc_verifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("country", sa.String(2), nullable=False),
        sa.Column("id_type", sa.String(10), nullable=False),
        sa.Column("id_last4", sa.String(4), nullable=False),
        sa.Column("id_number_hash", sa.String(64), nullable=False),
        sa.Column("id_number_encrypted", sa.Text(), nullable=True),
        sa.Column("first_name", sa.String(100), nullable=False),
        sa.Column("last_name", sa.String(100), nullable=False),
        sa.Column("date_of_birth", sa.Date(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("provider_job_id", sa.String(64), nullable=True),
        sa.Column("provider_user_id", sa.String(64), nullable=True),
        sa.Column("provider_result", sa.String(20), nullable=True),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("consent_at", TS, nullable=False),
        sa.Column("submitted_at", TS, nullable=True),
        sa.Column("last_polled_at", TS, nullable=True),
        sa.Column("decided_at", TS, nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_kyc_verifications_user_id_users"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kyc_verifications")),
        sa.UniqueConstraint("provider_job_id", name=op.f("uq_kyc_verifications_provider_job_id")),
    )
    op.create_index(op.f("ix_kyc_verifications_user_id"), "kyc_verifications", ["user_id"])
    op.create_index(op.f("ix_kyc_verifications_id_number_hash"), "kyc_verifications", ["id_number_hash"])
    op.create_index(op.f("ix_kyc_verifications_status"), "kyc_verifications", ["status"])

    op.create_table(
        "webhook_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("event_key", sa.String(128), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("received_at", TS, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_events")),
        sa.UniqueConstraint("provider", "event_key", name="uq_webhook_events_provider_event_key"),
    )


def downgrade() -> None:
    op.drop_table("webhook_events")
    op.drop_table("kyc_verifications")
    op.drop_column("users", "expected_salary_day")
