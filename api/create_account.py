"""Sunucuda elle hesap açar (kayıt sayfası dışında). API bilgisayarında, api klasöründe çalıştırılır.

Kullanım:
    python create_account.py

Şifre düz metin olarak saklanmaz: rastgele bir "tuz" (salt) ile birlikte PBKDF2 ile hash'lenir
ve backup.db'deki accounts tablosuna sadece hash yazılır.
E-posta adresi doğrulanmış sayılır (hesabı sunucuya erişimi olan kişi açıyor). Yeni tarayıcıdan
girişte kod bu adrese gider, o yüzden doğru yazılmalı.
"""
import getpass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from api import EMAIL_PATTERN, PASSWORD_MIN_LENGTH, new_password_fields   # kurallar api.py ile aynı olsun
from models import Account, Session


def main():
    company = input("Şirket adı: ").strip()
    username = input("Kullanıcı adı: ").strip()
    email = input("E-posta: ").strip()
    password = getpass.getpass("Şifre: ")
    if getpass.getpass("Şifre (tekrar): ") != password:
        print("Şifreler aynı değil, hesap açılmadı.")
        return
    if not company or not username or not password:
        print("Şirket adı, kullanıcı adı ve şifre boş olamaz, hesap açılmadı.")
        return
    if not EMAIL_PATTERN.match(email):
        print("E-posta adresi geçerli değil, hesap açılmadı.")
        return
    if len(password) < PASSWORD_MIN_LENGTH:
        print("Şifre en az %d karakter olmalı, hesap açılmadı." % PASSWORD_MIN_LENGTH)
        return

    now = datetime.now().isoformat(timespec="seconds")
    try:
        with Session() as db, db.begin():
            if db.scalar(select(Account.id).where(func.lower(Account.email) == email.lower())):
                print("Bu e-postayla bir hesap zaten var, hesap açılmadı.")
                return
            db.add(Account(username=username, company=company, email=email, created_at=now, email_verified_at=now,
                           **new_password_fields(password)))
    except IntegrityError:
        print("Bu kullanıcı adıyla bir hesap zaten var, hesap açılmadı.")
        return
    print("Hesap açıldı:", username)


if __name__ == "__main__":
    main()
