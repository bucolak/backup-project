"""Başlangıç: bütün tablolar (models.py'nin ilk hâli).

Yeni kurulumda "alembic upgrade head" bu tabloları oluşturur.
SQLAlchemy'den önce oluşturulmuş veritabanında tablolar zaten bu hâlde: o veritabanı
"alembic stamp 0001" ile bu noktada işaretlenir (tablolara dokunulmaz, sadece Alembic'e "buradasın" denir).

Revision ID: 0001
Revises:
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası (ilk migration: öncesi yok)
revision: str = '0001'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tabloları oluştur
    op.create_table('accounts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('username', sa.Text(), nullable=False),
    sa.Column('salt', sa.Text(), nullable=False),
    sa.Column('iterations', sa.Integer(), nullable=False),
    sa.Column('hash', sa.Text(), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('username'),
    sqlite_autoincrement=True
    )
    op.create_table('events',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=True),
    sa.Column('machine_id', sa.Text(), nullable=True),
    sa.Column('time', sa.Text(), nullable=True),
    sa.Column('kind', sa.Text(), nullable=True),
    sa.Column('job', sa.Text(), nullable=True),
    sa.Column('params', sa.JSON(none_as_null=True), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sqlite_autoincrement=True
    )
    op.create_table('jobs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('machine_id', sa.Text(), nullable=True),
    sa.Column('source', sa.Text(), nullable=True),
    sa.Column('target_type', sa.Text(), nullable=True),
    sa.Column('target', sa.Text(), nullable=True),
    sa.Column('schedule', sa.JSON(none_as_null=True), nullable=True),
    sa.Column('mode', sa.Text(), server_default='copy', nullable=True),
    sa.Column('compression', sa.Text(), server_default='none', nullable=True),
    sa.Column('backup_type', sa.Text(), server_default='full', nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sqlite_autoincrement=True
    )
    op.create_table('logs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('machine_id', sa.Text(), nullable=True),
    sa.Column('account_id', sa.Integer(), nullable=True),
    sa.Column('time', sa.Text(), nullable=True),
    sa.Column('level', sa.Text(), nullable=True),
    sa.Column('message', sa.Text(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('code', sa.Text(), nullable=True),
    sa.Column('params', sa.JSON(none_as_null=True), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sqlite_autoincrement=True
    )
    op.create_table('machine_status',
    sa.Column('machine_id', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.Text(), nullable=True),
    sa.Column('status', sa.JSON(none_as_null=True), nullable=True),
    sa.PrimaryKeyConstraint('machine_id')
    )
    op.create_table('machines',
    sa.Column('id', sa.Text(), nullable=False),
    sa.Column('secret_hash', sa.Text(), nullable=False),
    sa.Column('name', sa.Text(), nullable=True),
    sa.Column('created_at', sa.Text(), nullable=True),
    sa.Column('account_id', sa.Integer(), nullable=True),
    sa.Column('pair_code', sa.Text(), nullable=True),
    sa.Column('pair_expires', sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('account_id', 'name'),
    sa.UniqueConstraint('pair_code')
    )
    op.create_table('problems',
    sa.Column('machine_id', sa.Text(), nullable=False),
    sa.Column('kind', sa.Text(), nullable=False),
    sa.Column('job_id', sa.Integer(), nullable=False),
    sa.Column('opened_at', sa.Text(), nullable=True),
    sa.Column('params', sa.JSON(none_as_null=True), nullable=True),
    sa.Column('service_time', sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint('machine_id', 'kind', 'job_id')
    )
    op.create_table('restore_requests',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('machine_id', sa.Text(), nullable=True),
    sa.Column('source', sa.Text(), nullable=True),
    sa.Column('target', sa.Text(), nullable=True),
    sa.Column('target_type', sa.Text(), nullable=True),
    sa.Column('kind', sa.Text(), nullable=True),
    sa.Column('path', sa.Text(), nullable=True),
    sa.Column('status', sa.Text(), nullable=True),
    sa.Column('files', sa.JSON(none_as_null=True), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sqlite_autoincrement=True
    )
    op.create_table('job_channels',
    sa.Column('job_id', sa.Integer(), nullable=False),
    sa.Column('channel_id', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('job_id', 'channel_id')
    )
    op.create_table('job_health',
    sa.Column('job_id', sa.Integer(), nullable=False),
    sa.Column('machine_id', sa.Text(), nullable=True),
    sa.Column('first_seen', sa.Text(), nullable=True),
    sa.Column('last_success', sa.Text(), nullable=True),
    sa.Column('last_finished', sa.Text(), nullable=True),
    sa.Column('last_started', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('job_id')
    )
    op.create_table('runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('machine_id', sa.Text(), nullable=True),
    sa.Column('job_id', sa.Integer(), nullable=True),
    sa.Column('started', sa.Text(), nullable=True),
    sa.Column('finished', sa.Text(), nullable=True),
    sa.Column('files', sa.Integer(), nullable=True),
    sa.Column('failed', sa.Integer(), nullable=True),
    sa.ForeignKeyConstraint(['job_id'], ['jobs.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('job_id', 'finished'),
    sqlite_autoincrement=True
    )


def downgrade() -> None:
    # Geri al: tabloları sil
    op.drop_table('runs')
    op.drop_table('job_health')
    op.drop_table('job_channels')
    op.drop_table('restore_requests')
    op.drop_table('problems')
    op.drop_table('machines')
    op.drop_table('machine_status')
    op.drop_table('logs')
    op.drop_table('jobs')
    op.drop_table('events')
    op.drop_table('accounts')
