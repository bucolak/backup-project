"""Bildirim kanalı onayı: her kanal (e-posta, Pushover...) adresine gönderilen 6 haneli kodla onaylanır.
Onaylanmamış kanala bildirim gitmez. Bu tablodan önce eklenmiş kanalların satırı yoktur: onaylanmamış sayılır.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-13
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0013'
down_revision: Union[str, Sequence[str], None] = '0012'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tablo yapısını yeni hâline getir
    op.create_table(
        'channel_checks',
        sa.Column('channel_id', sa.Text(), primary_key=True),
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('accounts.id', ondelete='CASCADE'), nullable=False),
        sa.Column('type', sa.Text(), nullable=True),
        sa.Column('address', sa.Text(), nullable=True),
        sa.Column('verified_at', sa.Text(), nullable=True),
        sa.Column('code_hash', sa.Text(), nullable=True),
        sa.Column('expires_at', sa.Text(), nullable=True),
        sa.Column('sent_at', sa.Text(), nullable=True),
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
    )


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    op.drop_table('channel_checks')