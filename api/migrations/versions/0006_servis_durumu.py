"""Servisin durumu: servis durdurulurken ya da bilgisayar kapanırken sunucuya haber verir.

- machines: service_state (running / stopped / shutdown) ve service_state_at (o duruma ne zaman geçtiği)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0006'
down_revision: Union[str, Sequence[str], None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('machines', schema=None) as batch_op:
        batch_op.add_column(sa.Column('service_state', sa.Text(), server_default='running', nullable=False))
        batch_op.add_column(sa.Column('service_state_at', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('machines', schema=None) as batch_op:
        batch_op.drop_column('service_state_at')
        batch_op.drop_column('service_state')