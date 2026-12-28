"""initial schema

Revision ID: 6b7e6d92de88
Revises:
Create Date: 2026-12-28 09:39:34.139243

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6b7e6d92de88'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create initial schema on a fresh DB, or add accounts.is_default on an existing DB."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if 'users' not in tables:
        op.create_table(
            'users',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('username', sa.String(length=80), nullable=False, unique=True),
            sa.Column('email', sa.String(length=120), nullable=False, unique=True),
            sa.Column('password_hash', sa.String(length=256), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('password_reset_token', sa.String(length=64), nullable=True),
            sa.Column('password_reset_sent_at', sa.DateTime(), nullable=True),
        )

    if 'accounts' not in tables:
        op.create_table(
            'accounts',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('name', sa.String(length=100), nullable=False),
            sa.Column('type', sa.String(length=50), nullable=False),
            sa.Column('is_default', sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column('initial_balance', sa.Float(), nullable=True),
            sa.Column('current_balance', sa.Float(), nullable=True),
        )
    else:
        existing_cols = {c['name'] for c in inspector.get_columns('accounts')}
        if 'is_default' not in existing_cols:
            with op.batch_alter_table('accounts', schema=None) as batch_op:
                batch_op.add_column(
                    sa.Column('is_default', sa.Boolean(), nullable=False, server_default=sa.false())
                )

    if 'transactions' not in tables:
        op.create_table(
            'transactions',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('account_id', sa.Integer(), sa.ForeignKey('accounts.id', ondelete='CASCADE'), nullable=False),
            sa.Column('type', sa.String(length=10), nullable=False),
            sa.Column('amount', sa.Float(), nullable=False),
            sa.Column('category', sa.String(length=50), nullable=False),
            sa.Column('description', sa.String(length=200), nullable=True),
            sa.Column('person_name', sa.String(length=100), nullable=True),
            sa.Column('date', sa.Date(), nullable=False),
        )

    if 'upcoming_payments' not in tables:
        op.create_table(
            'upcoming_payments',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('title', sa.String(length=100), nullable=False),
            sa.Column('amount', sa.Float(), nullable=False),
            sa.Column('due_date', sa.Date(), nullable=False),
            sa.Column('status', sa.String(length=10), nullable=True),
            sa.Column('category', sa.String(length=50), nullable=False),
        )

    if 'budgets' not in tables:
        op.create_table(
            'budgets',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('category', sa.String(length=50), nullable=False),
            sa.Column('limit_amount', sa.Float(), nullable=False),
            sa.Column('month', sa.Date(), nullable=False),
        )

    if 'promo_deals' not in tables:
        op.create_table(
            'promo_deals',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
            sa.Column('market', sa.String(length=20), nullable=False),
            sa.Column('product', sa.String(length=200), nullable=False),
            sa.Column('price', sa.Float(), nullable=True),
            sa.Column('discount_pct', sa.Float(), nullable=True),
            sa.Column('image_url', sa.Text(), nullable=True),
            sa.Column('ocr_text', sa.Text(), nullable=True),
            sa.Column('source_page', sa.Text(), nullable=True),
            sa.Column('scraped_at', sa.DateTime(), nullable=False),
        )
        op.create_index('ix_promo_deals_market', 'promo_deals', ['market'])
        op.create_index('ix_promo_deals_product', 'promo_deals', ['product'])
        op.create_index('ix_promo_deals_scraped_at', 'promo_deals', ['scraped_at'])


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('accounts', schema=None) as batch_op:
        batch_op.drop_column('is_default')
