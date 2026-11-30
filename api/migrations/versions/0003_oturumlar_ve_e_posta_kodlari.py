"""Oturumlar ve e-posta kodları.

- sessions: panel oturumları (önce API'nin hafızasındaydı; artık yeniden başlatınca kapanmıyor)
- trusted_devices: "30 gün hatırla" seçilen tarayıcılar
- auth_codes: e-posta doğrulama, yeni tarayıcıda giriş ve şifre sıfırlama kodları
- accounts.email_verified_at: e-postanın doğrulandığı an. Var olan hesaplar doğrulanmış sayılır.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-30
"""
from datetime import datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tablo yapısını yeni hâline getir
    op.create_table('auth_codes',
    sa.Column('ticket_hash', sa.Text(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=True),
    sa.Column('purpose', sa.Text(), nullable=False),
    sa.Column('code_hash', sa.Text(), nullable=False),
    sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
    sa.Column('sent_at', sa.Text(), nullable=False),
    sa.Column('expires_at', sa.Text(), nullable=False),
    sa.Column('remember', sa.Integer(), server_default='0', nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('ticket_hash')
    )
    op.create_table('sessions',
    sa.Column('token_hash', sa.Text(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=True),
    sa.Column('last_seen', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('token_hash')
    )
    op.create_table('trusted_devices',
    sa.Column('token_hash', sa.Text(), nullable=False),
    sa.Column('account_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.Text(), nullable=True),
    sa.Column('expires_at', sa.Text(), nullable=False),
    sa.Column('device', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('token_hash')
    )
    with op.batch_alter_table('accounts', schema=None) as batch_op:
        batch_op.add_column(sa.Column('email_verified_at', sa.Text(), nullable=True))
    # Bu migration'dan önce açılmış hesaplar doğrulanmış sayılır (açılış zamanıyla; o yoksa şimdiki zamanla)
    op.execute(sa.text("UPDATE accounts SET email_verified_at = COALESCE(created_at, :now)")
               .bindparams(now=datetime.now().isoformat(timespec="seconds")))



def downgrade() -> None:
    # Geri al: önceki hâline döndür
    with op.batch_alter_table('accounts', schema=None) as batch_op:
        batch_op.drop_column('email_verified_at')

    op.drop_table('trusted_devices')
    op.drop_table('sessions')
    op.drop_table('auth_codes')
