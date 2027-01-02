"""Yönetim paneli hesabı açar (sadece sunucuda; panelden açılamaz). API klasöründe, API'nin kullanıcısıyla çalıştırılır:

    sudo -u backupapp ../venv/bin/python create_admin.py

Yönetim hesabı hiçbir şirkete bağlı değil, şirket paneline giremez; sadece yönetim paneline (/admin/, SSH tüneliyle).
İki adımlı giriş zorunlu: komut bir anahtar ve QR kod verir, doğrulama uygulamasına (Google / Microsoft Authenticator)
eklenir, uygulamanın ilk kodu yazılınca hesap açılır. Aynı ad varsa şifre ve anahtar yenilenir (telefon değişince).
"""
import base64
import getpass
import secrets
import sys
import urllib.parse
from datetime import datetime

from sqlalchemy import delete, select

import cloud
from api import PASSWORD_MIN_LENGTH, TOTP_DIGITS, TOTP_ISSUER, TOTP_STEP, new_password_fields, totp_match
from models import Operator, OperatorSession, Session


def main():
    username = input("Admin username: ").strip()
    if not username:
        print("The username cannot be empty. Nothing was changed.")
        return
    password = getpass.getpass("Password: ")
    if getpass.getpass("Password (again): ") != password:
        print("The passwords do not match. Nothing was changed.")
        return
    if len(password) < max(PASSWORD_MIN_LENGTH, 12):
        print("The admin password must be at least 12 characters. Nothing was changed.")
        return

    secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
    label = urllib.parse.quote("%s admin:%s" % (TOTP_ISSUER, username))
    uri = "otpauth://totp/%s?secret=%s&issuer=%s&digits=%d&period=%d" % (
        label, secret, urllib.parse.quote(TOTP_ISSUER + " admin"), TOTP_DIGITS, TOTP_STEP)
    print()
    print("Add this key to your authenticator app (scan the QR code or type the key):")
    print("  Key:", " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)))
    try:
        import segno
        segno.make(uri, error="m").terminal(compact=True)
    except ImportError:
        print("  (QR code needs the segno package; type the key instead)")
    for _ in range(3):
        step = totp_match(secret, input("Code from the app: "))
        if step is not None:
            break
        print("That code is not right. Check the phone's clock and try again.")
    else:
        print("Three wrong codes. Nothing was changed.")
        return

    with Session() as db, db.begin():
        operator = db.scalar(select(Operator).where(Operator.username == username))
        if operator is None:
            operator = Operator(username=username, created_at=datetime.now().isoformat(timespec="seconds"))
            db.add(operator)
        for name, value in new_password_fields(password).items():
            setattr(operator, name, value)
        operator.totp_secret, operator.totp_last_step = cloud.seal({"secret": secret}), step
        db.flush()
        db.execute(delete(OperatorSession).where(OperatorSession.operator_id == operator.id))   # eski oturumlar kapanır
    print("Admin account ready:", username)
    print("Open it through an SSH tunnel: ssh -N -L 8480:127.0.0.1:8001 <user>@<server>, then http://localhost:8480/admin/")


if __name__ == "__main__":
    sys.exit(main())
