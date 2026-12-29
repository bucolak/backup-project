"""Şifreleme sadece 7z'de: sıkıştırması "None" olan şifreli işler 7z + şifreli olur.

Önce "None + şifreli" işte dosyalar sıkıştırılmadan şifreli 7z'ye konuyordu (seçilen None, çıkan 7z). Artık şifreleme
7z'nin seçeneği: bu işler 7z'ye geçer, şifreli kalır. Eski yedekler olduğu gibi durur.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-29
"""
from typing import Sequence, Union

from alembic import op


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0022'
down_revision: Union[str, Sequence[str], None] = '0021'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("UPDATE jobs SET compression = '7z' WHERE encrypt = 1 AND (compression IS NULL OR compression = 'none')")


def downgrade() -> None:
    # Geri alınmaz: hangi işin önce None olduğu bilinmiyor (7z + şifreli olarak çalışmaya devam eder)
    pass
