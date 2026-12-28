"""add assets portfolio table for gold, fx, stocks, funds, and crypto

Revision ID: f3a8c19e4b55
Revises: e2f7b05d3a44
Create Date: 2026-12-28 19:38:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'f3a8c19e4b55'
down_revision = 'e2f7b05d3a44'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table('assets'):
        op.create_table(
            'assets',
            sa.Column('id', sa.Integer(), primary_key=True, nullable=False),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('name', sa.String(length=120), nullable=False),
            sa.Column('asset_type', sa.String(length=40), nullable=False, server_default='gold'),
            sa.Column('symbol', sa.String(length=20), nullable=True),
            sa.Column('quantity', sa.Numeric(16, 4), nullable=False, server_default='0'),
            sa.Column('unit_cost', sa.Numeric(12, 2), nullable=False, server_default='0'),
            sa.Column('current_price', sa.Numeric(12, 2), nullable=False, server_default='0'),
            sa.Column('notes', sa.String(length=240), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
        )
        op.create_index('ix_assets_user_id', 'assets', ['user_id'])


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table('assets'):
        op.drop_index('ix_assets_user_id', table_name='assets')
        op.drop_table('assets')
