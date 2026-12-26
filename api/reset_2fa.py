"""Sunucuda bir hesabın iki adımlı girişini (doğrulama uygulaması) kapatır: telefonu kaybolan ve kurtarma kodu da
kalmayan kullanıcı için. API bilgisayarında, api klasöründe çalıştırılır:

    sudo -u backupapp ../venv/bin/python reset_2fa.py <kullanıcı adı>

Hesap e-posta koduna döner; hatırlanan tarayıcılar unutulur ve açık oturumlar kapanır. Kullanıcı panele girince
Ayarlar > Hesap'tan iki adımlı girişi yeniden açabilir. Önce kişinin gerçekten hesabın sahibi olduğundan emin olun.
"""
import sys

from sqlalchemy import delete, select

from models import Account, LoginSession, Session, TrustedDevice


def main():
    if len(sys.argv) != 2:
        print("Usage: python reset_2fa.py <username>")
        sys.exit(1)
    with Session() as db, db.begin():
        account = db.scalar(select(Account).where(Account.username == sys.argv[1]))
        if account is None:
            print("No account with this username.")
            sys.exit(1)
        if not account.totp_secret and not account.totp_pending:
            print("Two-step verification is not on for this account. Nothing changed.")
            return
        account.totp_secret = account.totp_pending = account.totp_enabled_at = account.recovery_codes = None
        account.totp_last_step = None
        db.execute(delete(TrustedDevice).where(TrustedDevice.account_id == account.id))
        db.execute(delete(LoginSession).where(LoginSession.account_id == account.id))
    print("Two-step verification is off for %s. The next sign-in asks for an e-mail code." % sys.argv[1])


if __name__ == "__main__":
    main()
