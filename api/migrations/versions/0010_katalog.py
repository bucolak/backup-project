"""Katalog: her yedekten sonra kaynakta ne değişti (Geri yükle'de "o tarihteki hali" görünümü için).
İşlere "son kaç yedek saklansın" (keep).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-06
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0010'
down_revision: Union[str, Sequence[str], None] = '0009'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tablo yapısını yeni hâline getir
    op.create_table(
        'catalog_runs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('job_id', sa.Integer(), sa.ForeignKey('jobs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('folder', sa.Text(), nullable=False),
        sa.Column('created_at', sa.Text(), nullable=False),
        sa.Column('changed', sa.JSON(), nullable=True),
        sa.Column('deleted', sa.JSON(), nullable=True),
        sqlite_autoincrement=True,
    )
    op.create_index('ix_catalog_runs_job_id', 'catalog_runs', ['job_id'])
    op.add_column('jobs', sa.Column('keep', sa.Integer(), nullable=True))


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    with op.batch_alter_table('jobs') as batch:
        batch.drop_column('keep')
    op.drop_index('ix_catalog_runs_job_id', table_name='catalog_runs')
    op.drop_table('catalog_runs')