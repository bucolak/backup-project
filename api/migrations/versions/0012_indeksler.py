"""İndeksler: Loglar, Genel bakış ve olaylar hesaba (ya da makineye) ve zamana göre aranıyor; bu sütunlar için
"fihrist" (indeks). Yoksa veritabanı her sorguda tablonun bütün satırlarını okur.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-13
"""
from typing import Sequence, Union

from alembic import op


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0012'
down_revision: Union[str, Sequence[str], None] = '0011'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Loglar sayfası: bir hesabın logları, en yeniden eskiye
    op.create_index('ix_logs_account_time', 'logs', ['account_id', 'time'])
    # Genel bakış ve haftalık rapor: bir hesabın olayları, zamana göre
    op.create_index('ix_events_account_time', 'events', ['account_id', 'time'])
    # Genel bakış: hesabın makinelerinin son 14 gündeki çalışmaları
    op.create_index('ix_runs_machine_finished', 'runs', ['machine_id', 'finished'])


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    op.drop_index('ix_runs_machine_finished', table_name='runs')
    op.drop_index('ix_events_account_time', table_name='events')
    op.drop_index('ix_logs_account_time', table_name='logs')