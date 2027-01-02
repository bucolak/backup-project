"""Yönetim paneli: yönetici hesapları, oturumları ve "kim ne yaptı" kaydı.

Revision ID: 0023
Revises: 0022
Create Date: 2027-01-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0023'
down_revision: Union[str, Sequence[str], None] = '0022'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'operators',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('username', sa.Text(), nullable=False, unique=True),
        sa.Column('salt', sa.Text(), nullable=False),
        sa.Column('iterations', sa.Integer(), nullable=False),
        sa.Column('hash', sa.Text(), nullable=False),
        sa.Column('totp_secret', sa.Text(), nullable=False),
        sa.Column('totp_last_step', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.Text(), nullable=False),
        sa.Column('last_login_at', sa.Text(), nullable=True),
        sqlite_autoincrement=True,
    )
    op.create_table(
        'operator_sessions',
        sa.Column('token_hash', sa.Text(), primary_key=True),
        sa.Column('operator_id', sa.Integer(), sa.ForeignKey('operators.id', ondelete='CASCADE'), nullable=False),
        sa.Column('created_at', sa.Text(), nullable=False),
        sa.Column('last_seen', sa.Text(), nullable=False),
    )
    op.create_table(
        'audit_log',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('time', sa.Text(), nullable=False),
        sa.Column('account_id', sa.Integer(), nullable=True),
        sa.Column('operator', sa.Text(), nullable=True),
        sa.Column('actor', sa.Text(), nullable=True),
        sa.Column('action', sa.Text(), nullable=False),
        sa.Column('params', sa.JSON(), nullable=True),
        sa.Column('ip', sa.Text(), nullable=True),
        sa.Column('risky', sa.Integer(), nullable=False, server_default='0'),
        sqlite_autoincrement=True,
    )
    op.create_index('ix_audit_time', 'audit_log', ['time'])
    op.create_index('ix_audit_account_time', 'audit_log', ['account_id', 'time'])


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    op.drop_table('audit_log')
    op.drop_table('operator_sessions')
    op.drop_table('operators')
