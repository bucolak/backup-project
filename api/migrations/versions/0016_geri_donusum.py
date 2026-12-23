"""Geri dönüşüm klasörü: işte recycle_free_gb (Taşı + yerel hedef; boş yer sınırı, GB).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0016'
down_revision: Union[str, Sequence[str], None] = '0015'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # İşe geri dönüşüm klasörünün boş yer sınırı (eski işlerde boş: kapalı)
    op.add_column('jobs', sa.Column('recycle_free_gb', sa.Integer(), nullable=True))


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    op.drop_column('jobs', 'recycle_free_gb')
