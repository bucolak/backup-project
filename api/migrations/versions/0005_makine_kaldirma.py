"""Makine kaldırma: kaldırma kodları ve makinenin durumu.

- enroll_codes: purpose (setup / remove) ve machine_id (kaldırma kodunun makinesi)
- machines: state, removal_requested_at, removal_warned_at, removed_at, removed_via, removed_by, system, version
- machines: (account_id, name) tekliği veritabanından kalkar; kural artık kodda ve sadece çalışan makineler için
  (kaldırılmış makinenin adı yeni makineye verilebilsin)
- Eski kayıtlar: hesaba bağlı olmayan makineler "removed" olur

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0005'
down_revision: Union[str, Sequence[str], None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def machines_table(unique):
    # machines tablosunun bu migration'dan önceki sütunları (SQLite'ta tablo bu tanımla yeniden kurulur)
    columns = [sa.Column('id', sa.Text(), nullable=False), sa.Column('secret_hash', sa.Text(), nullable=False),
               sa.Column('name', sa.Text(), nullable=True), sa.Column('created_at', sa.Text(), nullable=True),
               sa.Column('account_id', sa.Integer(), nullable=True), sa.PrimaryKeyConstraint('id')]
    if unique:
        columns.append(sa.UniqueConstraint('account_id', 'name'))
    return sa.Table('machines', sa.MetaData(), *columns)


def upgrade() -> None:
    # Tablo yapısını yeni hâline getir
    with op.batch_alter_table('enroll_codes', schema=None) as batch_op:
        batch_op.add_column(sa.Column('purpose', sa.Text(), server_default='setup', nullable=False))
        batch_op.add_column(sa.Column('machine_id', sa.Text(), nullable=True))

    # (account_id, name) tekliğinin adı yok: SQLite'ta tablo tekliksiz tanımla yeniden kurulur,
    # PostgreSQL'de kendi verdiği adla silinir
    if op.get_bind().dialect.name == "sqlite":
        batch = op.batch_alter_table('machines', recreate='always', copy_from=machines_table(unique=False))
    else:
        op.drop_constraint('machines_account_id_name_key', 'machines', type_='unique')
        batch = op.batch_alter_table('machines', schema=None)
    with batch as batch_op:
        batch_op.add_column(sa.Column('state', sa.Text(), server_default='active', nullable=False))
        batch_op.add_column(sa.Column('removal_requested_at', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('removal_warned_at', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('removed_at', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('removed_via', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('removed_by', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('system', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('version', sa.Text(), nullable=True))

    op.execute("UPDATE machines SET state = 'removed' WHERE account_id IS NULL")


def downgrade() -> None:
    # Geri al: önceki hâline döndür (aynı hesapta aynı adlı iki makine varsa geri alınamaz)
    with op.batch_alter_table('machines', schema=None) as batch_op:
        for column in ('version', 'system', 'removed_by', 'removed_via', 'removed_at', 'removal_warned_at', 'removal_requested_at', 'state'):
            batch_op.drop_column(column)
        batch_op.create_unique_constraint('machines_account_id_name_key', ['account_id', 'name'])

    with op.batch_alter_table('enroll_codes', schema=None) as batch_op:
        batch_op.drop_column('machine_id')
        batch_op.drop_column('purpose')