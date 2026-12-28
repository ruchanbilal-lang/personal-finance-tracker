"""add credit_limit column to accounts for credit card limit & utilization tracking

Revision ID: e2f7b05d3a44
Revises: d1e6a94c2f33
Create Date: 2026-12-28 18:32:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e2f7b05d3a44'
down_revision: Union[str, Sequence[str], None] = 'd1e6a94c2f33'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c['name'] for c in inspector.get_columns('accounts')}
    if 'credit_limit' not in cols:
        with op.batch_alter_table('accounts', schema=None) as batch_op:
            batch_op.add_column(sa.Column('credit_limit', sa.Numeric(12, 2), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c['name'] for c in inspector.get_columns('accounts')}
    if 'credit_limit' in cols:
        with op.batch_alter_table('accounts', schema=None) as batch_op:
            batch_op.drop_column('credit_limit')
