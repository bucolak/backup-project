"""Kaldırılan makineler listesi: makine hesaptan çıkınca hangi hesaptan, ne zaman, nasıl çıktığı.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-05
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0008'
down_revision: Union[str, Sequence[str], None] = '0007'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tablo yapısını yeni hâline getir
    op.add_column('machines', sa.Column('removed_account_id', sa.Integer(), nullable=True))
    op.add_column('machines', sa.Column('removed_at', sa.Text(), nullable=True))
    op.add_column('machines', sa.Column('removed_how', sa.Text(), nullable=True))


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    with op.batch_alter_table('machines') as batch:
        batch.drop_column('removed_how')
        batch.drop_column('removed_at')
        batch.drop_column('removed_account_id')