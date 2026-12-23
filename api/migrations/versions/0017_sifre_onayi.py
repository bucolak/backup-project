"""Şifre onayı: oturumda şifrenin en son ne zaman onaylandığı (confirmed_at).

İş eklemek, işin kaynağını / hedefini / işlemini değiştirmek, yedekleri silmek, makine eklemek ya da kaldırmak gibi
işlemlerden önce panel şifreyi yeniden sorar (son 10 dakikada sorulmadıysa).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0017'
down_revision: Union[str, Sequence[str], None] = '0016'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Açık oturumlarda boş: ilk kritik işlemde şifre sorulur
    op.add_column('sessions', sa.Column('confirmed_at', sa.Text(), nullable=True))


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    op.drop_column('sessions', 'confirmed_at')
