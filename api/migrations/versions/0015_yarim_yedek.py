"""Yarım kalan yedekler: katalog kaydında "incomplete" (Geri yükle'de "Incomplete" olarak görünür).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-21
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0015'
down_revision: Union[str, Sequence[str], None] = '0014'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Katalog kaydına yarım yedek bilgisi (eski kayıtlarda boş: hepsi tamamlanmış yedek)
    op.add_column('catalog_runs', sa.Column('incomplete', sa.JSON(), nullable=True))


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    op.drop_column('catalog_runs', 'incomplete')
