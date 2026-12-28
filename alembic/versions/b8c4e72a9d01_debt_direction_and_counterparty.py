"""add direction and counterparty columns to upcoming_payments

Revision ID: b8c4e72a9d01
Revises: a4f9c21e0b12
Create Date: 2026-12-28 16:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b8c4e72a9d01'
down_revision: Union[str, Sequence[str], None] = 'a4f9c21e0b12'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c['name'] for c in inspector.get_columns('upcoming_payments')}
    with op.batch_alter_table('upcoming_payments', schema=None) as batch_op:
        if 'direction' not in cols:
            batch_op.add_column(
                sa.Column('direction', sa.String(length=12), nullable=False, server_default='payable')
            )
        if 'counterparty' not in cols:
            batch_op.add_column(
                sa.Column('counterparty', sa.String(length=100), nullable=True)
            )


def downgrade() -> None:
    with op.batch_alter_table('upcoming_payments', schema=None) as batch_op:
        batch_op.drop_column('counterparty')
        batch_op.drop_column('direction')
