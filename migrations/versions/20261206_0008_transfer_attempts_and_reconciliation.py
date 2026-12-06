"""transfer attempts and reconciliation

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-06
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0008'
down_revision: str | None = '0007'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table('reconciliation_issues',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=40), nullable=False),
    sa.Column('subject_type', sa.String(length=20), nullable=False),
    sa.Column('subject_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=True),
    sa.Column('local_status', sa.String(length=30), nullable=True),
    sa.Column('provider_status', sa.String(length=30), nullable=True),
    sa.Column('detail', sa.String(length=255), nullable=True),
    sa.Column('occurrences', sa.Integer(), nullable=False),
    sa.Column('created_at', TS, nullable=False),
    sa.Column('last_seen_at', TS, nullable=False),
    sa.Column('resolved_at', TS, nullable=True),
    sa.Column('resolved_by', sa.Uuid(), nullable=True),
    sa.Column('resolution_note', sa.String(length=255), nullable=True),
    sa.ForeignKeyConstraint(['resolved_by'], ['users.id'], name=op.f('fk_reconciliation_issues_resolved_by_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_reconciliation_issues_user_id_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_reconciliation_issues')),
    sa.UniqueConstraint('kind', 'subject_id', name='uq_reconciliation_issues_kind_subject')
    )
    op.create_index(op.f('ix_reconciliation_issues_resolved_at'), 'reconciliation_issues', ['resolved_at'], unique=False)
    op.create_index(op.f('ix_reconciliation_issues_user_id'), 'reconciliation_issues', ['user_id'], unique=False)
    op.create_table('transfer_attempts',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('transfer_id', sa.Uuid(), nullable=False),
    sa.Column('action', sa.String(length=20), nullable=False),
    sa.Column('outcome', sa.String(length=20), nullable=False),
    sa.Column('provider_status', sa.String(length=30), nullable=True),
    sa.Column('error', sa.String(length=255), nullable=True),
    sa.Column('retryable', sa.Boolean(), nullable=True),
    sa.Column('created_at', TS, nullable=False),
    sa.ForeignKeyConstraint(['transfer_id'], ['transfers.id'], name=op.f('fk_transfer_attempts_transfer_id_transfers'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_transfer_attempts'))
    )
    op.create_index(op.f('ix_transfer_attempts_transfer_id'), 'transfer_attempts', ['transfer_id'], unique=False)
    op.add_column('transfers', sa.Column('provider_status', sa.String(length=30), nullable=True))
    op.add_column('transfers', sa.Column('next_attempt_at', TS, nullable=True))
    op.add_column('transfers', sa.Column('settle_entry_id', sa.Uuid(), nullable=True))
    op.add_column('transfers', sa.Column('return_entry_id', sa.Uuid(), nullable=True))
    op.create_index(op.f('ix_transfers_next_attempt_at'), 'transfers', ['next_attempt_at'], unique=False)
    op.create_foreign_key(op.f('fk_transfers_settle_entry_id_journal_entries'), 'transfers', 'journal_entries', ['settle_entry_id'], ['id'], ondelete='RESTRICT')
    op.create_foreign_key(op.f('fk_transfers_return_entry_id_journal_entries'), 'transfers', 'journal_entries', ['return_entry_id'], ['id'], ondelete='RESTRICT')


def downgrade() -> None:
    op.drop_constraint(op.f('fk_transfers_return_entry_id_journal_entries'), 'transfers', type_='foreignkey')
    op.drop_constraint(op.f('fk_transfers_settle_entry_id_journal_entries'), 'transfers', type_='foreignkey')
    op.drop_index(op.f('ix_transfers_next_attempt_at'), table_name='transfers')
    op.drop_column('transfers', 'return_entry_id')
    op.drop_column('transfers', 'settle_entry_id')
    op.drop_column('transfers', 'next_attempt_at')
    op.drop_column('transfers', 'provider_status')
    op.drop_index(op.f('ix_transfer_attempts_transfer_id'), table_name='transfer_attempts')
    op.drop_table('transfer_attempts')
    op.drop_index(op.f('ix_reconciliation_issues_user_id'), table_name='reconciliation_issues')
    op.drop_index(op.f('ix_reconciliation_issues_resolved_at'), table_name='reconciliation_issues')
    op.drop_table('reconciliation_issues')
