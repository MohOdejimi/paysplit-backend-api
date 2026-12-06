"""split_executions, split_execution_items and transfers

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-06
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0007'
down_revision: str | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table('split_executions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('reference', sa.String(length=60), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('trigger', sa.String(length=20), nullable=False),
    sa.Column('incoming_payment_id', sa.Uuid(), nullable=True),
    sa.Column('idempotency_key', sa.String(length=64), nullable=True),
    sa.Column('pay_cycle', sa.String(length=7), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('salary_amount', sa.BigInteger(), nullable=False),
    sa.Column('available_amount', sa.BigInteger(), nullable=False),
    sa.Column('total_allocated', sa.BigInteger(), nullable=False),
    sa.Column('remaining', sa.BigInteger(), nullable=False),
    sa.Column('status', sa.String(length=30), nullable=False),
    sa.Column('failure_reason', sa.String(length=40), nullable=True),
    sa.Column('created_at', TS, nullable=False),
    sa.Column('updated_at', TS, nullable=False),
    sa.Column('completed_at', TS, nullable=True),
    sa.ForeignKeyConstraint(['incoming_payment_id'], ['incoming_payments.id'], name=op.f('fk_split_executions_incoming_payment_id_incoming_payments'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_split_executions_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_split_executions')),
    sa.UniqueConstraint('incoming_payment_id', name='uq_split_executions_incoming_payment_id'),
    sa.UniqueConstraint('reference', name=op.f('uq_split_executions_reference')),
    sa.UniqueConstraint('user_id', 'idempotency_key', name='uq_split_executions_user_idempotency_key')
    )
    op.create_index(op.f('ix_split_executions_user_id'), 'split_executions', ['user_id'], unique=False)
    op.create_index('uq_split_executions_auto_cycle', 'split_executions', ['user_id', 'pay_cycle'], unique=True, postgresql_where=sa.text("trigger = 'auto'"), sqlite_where=sa.text("trigger = 'auto'"))
    op.create_table('split_execution_items',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('execution_id', sa.Uuid(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('rule_id', sa.Uuid(), nullable=True),
    sa.Column('rule_name', sa.String(length=60), nullable=False),
    sa.Column('destination_type', sa.String(length=20), nullable=False),
    sa.Column('destination_id', sa.Uuid(), nullable=False),
    sa.Column('destination_name', sa.String(length=200), nullable=True),
    sa.Column('method', sa.String(length=20), nullable=False),
    sa.Column('value', sa.BigInteger(), nullable=False),
    sa.Column('priority', sa.Integer(), nullable=False),
    sa.Column('requested', sa.BigInteger(), nullable=False),
    sa.Column('allocated', sa.BigInteger(), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('reason', sa.String(length=40), nullable=True),
    sa.Column('journal_entry_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', TS, nullable=False),
    sa.Column('updated_at', TS, nullable=False),
    sa.ForeignKeyConstraint(['execution_id'], ['split_executions.id'], name=op.f('fk_split_execution_items_execution_id_split_executions'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['journal_entry_id'], ['journal_entries.id'], name=op.f('fk_split_execution_items_journal_entry_id_journal_entries'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['rule_id'], ['split_rules.id'], name=op.f('fk_split_execution_items_rule_id_split_rules'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_split_execution_items')),
    sa.UniqueConstraint('execution_id', 'position', name='uq_split_execution_items_position')
    )
    op.create_index(op.f('ix_split_execution_items_destination_id'), 'split_execution_items', ['destination_id'], unique=False)
    op.create_index(op.f('ix_split_execution_items_execution_id'), 'split_execution_items', ['execution_id'], unique=False)
    op.create_index(op.f('ix_split_execution_items_rule_id'), 'split_execution_items', ['rule_id'], unique=False)
    op.create_table('transfers',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('reference', sa.String(length=100), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('split_execution_item_id', sa.Uuid(), nullable=True),
    sa.Column('beneficiary_id', sa.Uuid(), nullable=False),
    sa.Column('amount', sa.BigInteger(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('bank_code', sa.String(length=20), nullable=False),
    sa.Column('account_number', sa.String(length=20), nullable=False),
    sa.Column('account_name', sa.String(length=200), nullable=False),
    sa.Column('narration', sa.String(length=100), nullable=True),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('provider', sa.String(length=20), nullable=True),
    sa.Column('provider_transfer_id', sa.String(length=64), nullable=True),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('last_error', sa.String(length=255), nullable=True),
    sa.Column('reserve_entry_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', TS, nullable=False),
    sa.Column('updated_at', TS, nullable=False),
    sa.Column('completed_at', TS, nullable=True),
    sa.ForeignKeyConstraint(['beneficiary_id'], ['beneficiaries.id'], name=op.f('fk_transfers_beneficiary_id_beneficiaries'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reserve_entry_id'], ['journal_entries.id'], name=op.f('fk_transfers_reserve_entry_id_journal_entries'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['split_execution_item_id'], ['split_execution_items.id'], name=op.f('fk_transfers_split_execution_item_id_split_execution_items'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_transfers_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_transfers')),
    sa.UniqueConstraint('reference', name=op.f('uq_transfers_reference')),
    sa.UniqueConstraint('split_execution_item_id', name=op.f('uq_transfers_split_execution_item_id'))
    )
    op.create_index(op.f('ix_transfers_beneficiary_id'), 'transfers', ['beneficiary_id'], unique=False)
    op.create_index(op.f('ix_transfers_status'), 'transfers', ['status'], unique=False)
    op.create_index(op.f('ix_transfers_user_id'), 'transfers', ['user_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_transfers_user_id'), table_name='transfers')
    op.drop_index(op.f('ix_transfers_status'), table_name='transfers')
    op.drop_index(op.f('ix_transfers_beneficiary_id'), table_name='transfers')
    op.drop_table('transfers')
    op.drop_index(op.f('ix_split_execution_items_rule_id'), table_name='split_execution_items')
    op.drop_index(op.f('ix_split_execution_items_execution_id'), table_name='split_execution_items')
    op.drop_index(op.f('ix_split_execution_items_destination_id'), table_name='split_execution_items')
    op.drop_table('split_execution_items')
    op.drop_index('uq_split_executions_auto_cycle', table_name='split_executions', postgresql_where=sa.text("trigger = 'auto'"), sqlite_where=sa.text("trigger = 'auto'"))
    op.drop_index(op.f('ix_split_executions_user_id'), table_name='split_executions')
    op.drop_table('split_executions')
