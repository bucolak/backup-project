"""Tarihsiz yedek: işte dated (0: yedekler tarih klasörüne değil doğrudan hedefe; boş ya da 1: tarih klasörü).

Tarihsiz işte dosyanın en güncel hali hedefte kaynaktaki adıyla durur, eski halleri adına yazıldıkları yedeğin tarihini
alır (list~2026-12-27_02-00-00.bak). Katalog aynı kalır: sunucu gerçek adları katalogdan hesaplar.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-28
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0021'
down_revision: Union[str, Sequence[str], None] = '0020'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Eski işlerde boş: tarih klasörlü (bugünkü gibi)
    op.add_column('jobs', sa.Column('dated', sa.Integer(), nullable=True))


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    with op.batch_alter_table('jobs') as batch:
        batch.drop_column('dated')
