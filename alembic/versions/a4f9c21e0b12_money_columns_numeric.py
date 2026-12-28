"""convert monetary columns from Float to Numeric(12, 2)

Revision ID: a4f9c21e0b12
Revises: 6b7e6d92de88
Create Date: 2026-12-28 15:50:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a4f9c21e0b12'
down_revision: Union[str, Sequence[str], None] = '6b7e6d92de88'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Convert monetary columns to NUMERIC(12, 2) for exact decimal precision."""
    with op.batch_alter_table('accounts', schema=None) as batch_op:
        batch_op.alter_column(
            'initial_balance',
            existing_type=sa.Float(),
            type_=sa.Numeric(12, 2),
            nullable=False,
            existing_nullable=True,
            server_default='0.00',
        )
        batch_op.alter_column(
            'current_balance',
            existing_type=sa.Float(),
            type_=sa.Numeric(12, 2),
            nullable=False,
            existing_nullable=True,
            server_default='0.00',
        )

    with op.batch_alter_table('transactions', schema=None) as batch_op:
        batch_op.alter_column(
            'amount',
            existing_type=sa.Float(),
            type_=sa.Numeric(12, 2),
            existing_nullable=False,
        )

    with op.batch_alter_table('upcoming_payments', schema=None) as batch_op:
        batch_op.alter_column(
            'amount',
            existing_type=sa.Float(),
            type_=sa.Numeric(12, 2),
            existing_nullable=False,
        )

    with op.batch_alter_table('budgets', schema=None) as batch_op:
        batch_op.alter_column(
            'limit_amount',
            existing_type=sa.Float(),
            type_=sa.Numeric(12, 2),
            existing_nullable=False,
        )

    with op.batch_alter_table('promo_deals', schema=None) as batch_op:
        batch_op.alter_column(
            'price',
            existing_type=sa.Float(),
            type_=sa.Numeric(12, 2),
            existing_nullable=True,
        )


def downgrade() -> None:
    """Revert monetary columns back to Float."""
    with op.batch_alter_table('promo_deals', schema=None) as batch_op:
        batch_op.alter_column('price', existing_type=sa.Numeric(12, 2), type_=sa.Float(), existing_nullable=True)

    with op.batch_alter_table('budgets', schema=None) as batch_op:
        batch_op.alter_column('limit_amount', existing_type=sa.Numeric(12, 2), type_=sa.Float(), existing_nullable=False)

    with op.batch_alter_table('upcoming_payments', schema=None) as batch_op:
        batch_op.alter_column('amount', existing_type=sa.Numeric(12, 2), type_=sa.Float(), existing_nullable=False)

    with op.batch_alter_table('transactions', schema=None) as batch_op:
        batch_op.alter_column('amount', existing_type=sa.Numeric(12, 2), type_=sa.Float(), existing_nullable=False)

    with op.batch_alter_table('accounts', schema=None) as batch_op:
        batch_op.alter_column('current_balance', existing_type=sa.Numeric(12, 2), type_=sa.Float(), nullable=True)
        batch_op.alter_column('initial_balance', existing_type=sa.Numeric(12, 2), type_=sa.Float(), nullable=True)
