"""Kayıt sayfası ve kurulum kodları.

- accounts: şirket adı (company) ve e-posta (email)
- enroll_codes: makine başına tek kullanımlık kurulum kodları
- machines: eski eşleştirme kodunun sütunları (pair_code, pair_expires) silinir

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tablo yapısını yeni hâline getir
    op.create_table('enroll_codes',
    sa.Column('code', sa.Text(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.Text(), nullable=True),
    sa.Column('created_at', sa.Text(), nullable=True),
    sa.Column('expires_at', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('code')
    )
    with op.batch_alter_table('accounts', schema=None) as batch_op:
        batch_op.add_column(sa.Column('company', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('email', sa.Text(), nullable=True))

    with op.batch_alter_table('machines', schema=None) as batch_op:
        batch_op.drop_column('pair_expires')
        batch_op.drop_column('pair_code')

def downgrade() -> None:
    # Geri al: önceki hâline döndür
    with op.batch_alter_table('machines', schema=None) as batch_op:
        batch_op.add_column(sa.Column('pair_code', sa.TEXT(), nullable=True))
        batch_op.add_column(sa.Column('pair_expires', sa.TEXT(), nullable=True))

    with op.batch_alter_table('accounts', schema=None) as batch_op:
        batch_op.drop_column('email')
        batch_op.drop_column('company')

    op.drop_table('enroll_codes')
