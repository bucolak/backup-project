"""Silinen ya da kaynağı/hedefi değişen işlerin eski yedekleri (job_archives): Geri yükle'de görünür, oradan silinir.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-14
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0014'
down_revision: Union[str, Sequence[str], None] = '0013'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tablo yapısını yeni hâline getir
    op.create_table(
        'job_archives',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('accounts.id', ondelete='CASCADE'), nullable=False),
        sa.Column('machine_id', sa.Text(), nullable=False),
        sa.Column('source', sa.Text(), nullable=False),
        sa.Column('target_type', sa.Text(), nullable=False),
        sa.Column('target', sa.Text(), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('archived_at', sa.Text(), nullable=False),
        sa.Column('runs', sa.JSON(), nullable=True),
        sa.Column('delete_request_id', sa.Integer(), nullable=True),
        sqlite_autoincrement=True,
    )
    op.create_index('ix_job_archives_account_id', 'job_archives', ['account_id'])


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    op.drop_index('ix_job_archives_account_id', table_name='job_archives')
    op.drop_table('job_archives')
