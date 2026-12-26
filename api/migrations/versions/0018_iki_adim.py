"""İki adımlı giriş (doğrulama uygulaması, TOTP): hesapta anahtar, kurtarma kodları.

totp_secret: uygulamanın anahtarı (cloud.key ile şifreli); doluysa girişte e-posta kodu yerine uygulamanın kodu sorulur
totp_pending: kurulurken (kod henüz doğrulanmadı) anahtar; totp_last_step: en son kullanılan kodun zaman dilimi (aynı
kod iki kez kullanılamaz); recovery_codes: telefon kaybolursa kullanılacak tek kullanımlık kodların hash'leri (JSON)

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# Bu migration'ın numarası ve öncekinin numarası
revision: str = '0018'
down_revision: Union[str, Sequence[str], None] = '0017'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Eski hesaplarda boş: iki adımlı giriş kapalı (e-posta kodu)
    with op.batch_alter_table('accounts') as batch:
        batch.add_column(sa.Column('totp_secret', sa.Text(), nullable=True))
        batch.add_column(sa.Column('totp_pending', sa.Text(), nullable=True))
        batch.add_column(sa.Column('totp_enabled_at', sa.Text(), nullable=True))
        batch.add_column(sa.Column('totp_last_step', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('recovery_codes', sa.Text(), nullable=True))


def downgrade() -> None:
    # Geri al: önceki hâline döndür
    with op.batch_alter_table('accounts') as batch:
        for name in ('recovery_codes', 'totp_last_step', 'totp_enabled_at', 'totp_pending', 'totp_secret'):
            batch.drop_column(name)
