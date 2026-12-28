"""add recurring_transactions table for automated monthly incomes and expenses

Revision ID: d1e6a94c2f33
Revises: c9d5f83b1e22
Create Date: 2026-12-28 17:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd1e6a94c2f33'
down_revision: Union[str, Sequence[str], None] = 'c9d5f83b1e22'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if 'recurring_transactions' not in tables:
        op.create_table(
            'recurring_transactions',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('account_id', sa.Integer(), sa.ForeignKey('accounts.id', ondelete='CASCADE'), nullable=False),
            sa.Column('name', sa.String(length=100), nullable=False),
            sa.Column('type', sa.String(length=10), nullable=False),
            sa.Column('amount', sa.Numeric(12, 2), nullable=False),
            sa.Column('category', sa.String(length=50), nullable=False),
            sa.Column('description', sa.String(length=200), nullable=True),
            sa.Column('day_of_month', sa.Integer(), nullable=False, server_default='1'),
            sa.Column('next_run_date', sa.Date(), nullable=False),
            sa.Column('active', sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column('created_at', sa.DateTime(), nullable=True),
        )
    inspector = sa.inspect(bind)
    existing_idx = {ix['name'] for ix in inspector.get_indexes('recurring_transactions')}
    if 'ix_recurring_txns_user_active_next' not in existing_idx:
        op.create_index(
            'ix_recurring_txns_user_active_next',
            'recurring_transactions',
            ['user_id', 'active', 'next_run_date'],
        )


def downgrade() -> None:
    op.drop_index('ix_recurring_txns_user_active_next', table_name='recurring_transactions')
    op.drop_table('recurring_transactions')
