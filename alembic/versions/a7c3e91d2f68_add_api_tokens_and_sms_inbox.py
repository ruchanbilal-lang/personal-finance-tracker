"""add api_tokens and sms_inbox tables for automatic bank SMS forwarding

Revision ID: a7c3e91d2f68
Revises: f3a8c19e4b55
Create Date: 2026-12-28 19:55:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'a7c3e91d2f68'
down_revision = 'f3a8c19e4b55'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table('api_tokens'):
        op.create_table(
            'api_tokens',
            sa.Column('id', sa.Integer(), primary_key=True, nullable=False),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('name', sa.String(length=80), nullable=False),
            sa.Column('token_hash', sa.String(length=64), nullable=False, unique=True),
            sa.Column('prefix', sa.String(length=16), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('last_used_at', sa.DateTime(), nullable=True),
            sa.Column('revoked', sa.Boolean(), nullable=False, server_default=sa.false()),
        )
        op.create_index('ix_api_tokens_user_id', 'api_tokens', ['user_id'])
    if not inspector.has_table('sms_inbox'):
        op.create_table(
            'sms_inbox',
            sa.Column('id', sa.Integer(), primary_key=True, nullable=False),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
            sa.Column('raw_text', sa.String(length=2000), nullable=False),
            sa.Column('source', sa.String(length=40), nullable=False, server_default='api'),
            sa.Column('status', sa.String(length=12), nullable=False, server_default='pending'),
            sa.Column('received_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index('ix_sms_inbox_user_status', 'sms_inbox', ['user_id', 'status'])


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table('sms_inbox'):
        op.drop_index('ix_sms_inbox_user_status', table_name='sms_inbox')
        op.drop_table('sms_inbox')
    if inspector.has_table('api_tokens'):
        op.drop_index('ix_api_tokens_user_id', table_name='api_tokens')
        op.drop_table('api_tokens')
