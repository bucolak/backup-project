"""Makine kaldırma: panelden kaldırılan makine, servis kendini makineden silene kadar "kaldırılıyor" durumunda.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-05
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0006'
down_revision: Union[str, Sequence[str], None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tablo yapısını yeni hâline getir
    op.add_column('machines', sa.Column('removal_requested_at', sa.Text(), nullable=True))
    op.add_column('machines', sa.Column('removal_warned_at', sa.Text(), nullable=True))


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    with op.batch_alter_table('machines') as batch:
        batch.drop_column('removal_warned_at')
        batch.drop_column('removal_requested_at')