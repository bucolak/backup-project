"""Hesap dili: accounts.language (panelin ve hesaba giden e-postaların dili; boşsa varsayılan dil).

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tablo yapısını yeni hâline getir
    with op.batch_alter_table('accounts', schema=None) as batch_op:
        batch_op.add_column(sa.Column('language', sa.Text(), nullable=True))



def downgrade() -> None:
    # Geri al: önceki hâline döndür
    with op.batch_alter_table('accounts', schema=None) as batch_op:
        batch_op.drop_column('language')