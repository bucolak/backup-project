"""Bildirim kuralları: genel bildirim kanalları ve haftalık rapor (Ayarlar > Notifications).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0011'
down_revision: Union[str, Sequence[str], None] = '0010'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tablo yapısını yeni hâline getir
    op.create_table(
        'notification_rules',
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('accounts.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('kind', sa.Text(), primary_key=True),
        sa.Column('channel_ids', sa.JSON(), nullable=True),
        sa.Column('settings', sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    op.drop_table('notification_rules')