"""Yedek şifreleme: işte encrypt; servislerin gönderdiği kilitli yedek şifreleri (backup_keys).

backup_keys: her şifreli yedeğin (tarih klasörünün) rastgele şifresi, sunucunun açık anahtarıyla kilitli (sealed).
Kilidi sadece sunucudaki gizli anahtar (api/backup_key.pem) açar. id: arşivlerin salt alanındaki numara.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0019'
down_revision: Union[str, Sequence[str], None] = '0018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Eski işlerde boş: şifresiz
    op.add_column('jobs', sa.Column('encrypt', sa.Integer(), nullable=True))
    op.create_table(
        'backup_keys',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('machine_id', sa.Text(), nullable=False, index=True),
        sa.Column('target_type', sa.Text(), nullable=False),
        sa.Column('target', sa.Text(), nullable=False),
        sa.Column('folder', sa.Text(), nullable=False),
        sa.Column('sealed', sa.Text(), nullable=False),
        sa.Column('created_at', sa.Text(), nullable=False),
    )


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    op.drop_table('backup_keys')
    op.drop_column('jobs', 'encrypt')
