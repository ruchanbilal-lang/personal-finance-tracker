"""add recurring payments flag, savings_goals table, and performance indexes

Revision ID: c9d5f83b1e22
Revises: b8c4e72a9d01
Create Date: 2026-12-28 17:20:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c9d5f83b1e22'
down_revision: Union[str, Sequence[str], None] = 'b8c4e72a9d01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _ensure_index(inspector, table: str, index_name: str, columns: list) -> None:
    existing = {ix['name'] for ix in inspector.get_indexes(table)}
    if index_name not in existing:
        op.create_index(index_name, table, columns)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # 1. UpcomingPayment.is_recurring
    pay_cols = {c['name'] for c in inspector.get_columns('upcoming_payments')}
    if 'is_recurring' not in pay_cols:
        with op.batch_alter_table('upcoming_payments', schema=None) as batch_op:
            batch_op.add_column(
                sa.Column('is_recurring', sa.Boolean(), nullable=False, server_default=sa.false())
            )

    # 2. SavingsGoal table
    if 'savings_goals' not in tables:
        op.create_table(
            'savings_goals',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('name', sa.String(length=100), nullable=False),
            sa.Column('target_amount', sa.Numeric(12, 2), nullable=False),
            sa.Column('current_amount', sa.Numeric(12, 2), nullable=False, server_default='0.00'),
            sa.Column('target_date', sa.Date(), nullable=True),
            sa.Column('category', sa.String(length=50), nullable=False, server_default='Birikim'),
            sa.Column('created_at', sa.DateTime(), nullable=True),
        )

    # Re-inspect after potential table creation
    inspector = sa.inspect(bind)
    _ensure_index(inspector, 'accounts', 'ix_accounts_user_id', ['user_id'])
    _ensure_index(inspector, 'transactions', 'ix_transactions_user_date', ['user_id', 'date'])
    _ensure_index(inspector, 'transactions', 'ix_transactions_user_category', ['user_id', 'category'])
    _ensure_index(inspector, 'upcoming_payments', 'ix_upcoming_payments_user_status_due', ['user_id', 'status', 'due_date'])
    _ensure_index(inspector, 'budgets', 'ix_budgets_user_month', ['user_id', 'month'])
    _ensure_index(inspector, 'savings_goals', 'ix_savings_goals_user_id', ['user_id'])


def downgrade() -> None:
    op.drop_index('ix_savings_goals_user_id', table_name='savings_goals')
    op.drop_index('ix_budgets_user_month', table_name='budgets')
    op.drop_index('ix_upcoming_payments_user_status_due', table_name='upcoming_payments')
    op.drop_index('ix_transactions_user_category', table_name='transactions')
    op.drop_index('ix_transactions_user_date', table_name='transactions')
    op.drop_index('ix_accounts_user_id', table_name='accounts')
    op.drop_table('savings_goals')
    with op.batch_alter_table('upcoming_payments', schema=None) as batch_op:
        batch_op.drop_column('is_recurring')
