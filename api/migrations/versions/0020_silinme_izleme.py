"""Silinme izleme: bulut hedeflerindeki yedekler panelin dışından silinirse fark edilir (backup-watcher servisi).

watch_states: her şirketin her bulut hesabı için izleyicinin durumu (kaldığı yer, son kontrol, hata)
expected_deletions: sistemin kendi yaptığı silmeler (saklama kuralı, panelden silme): bunlar alarm vermez
deleted_copies: panelin dışından silinen yedek dosyaları ("Bilerek sildim" ya da geri gelince kalkar)

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0020'
down_revision: Union[str, Sequence[str], None] = '0019'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'watch_states',
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('accounts.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('kind', sa.Text(), primary_key=True),
        sa.Column('cursor', sa.Text(), nullable=True),
        sa.Column('status', sa.Text(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('checked_at', sa.Text(), nullable=True),
        sa.Column('full_at', sa.Text(), nullable=True),
    )
    op.create_table(
        'expected_deletions',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('machine_id', sa.Text(), nullable=False),
        sa.Column('target_type', sa.Text(), nullable=False),
        sa.Column('target', sa.Text(), nullable=False),
        sa.Column('folder', sa.Text(), nullable=False),
        sa.Column('created_at', sa.Text(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_table(
        'deleted_copies',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('machine_id', sa.Text(), nullable=False, index=True),
        sa.Column('job_id', sa.Integer(), nullable=False),
        sa.Column('target_type', sa.Text(), nullable=False),
        sa.Column('target', sa.Text(), nullable=False),
        sa.Column('path', sa.Text(), nullable=False),
        sa.Column('deleted_at', sa.Text(), nullable=False),
        sqlite_autoincrement=True,
    )


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    op.drop_table('deleted_copies')
    op.drop_table('expected_deletions')
    op.drop_table('watch_states')
