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
    company = input("Company name: ").strip()
    username = input("Username: ").strip()
    email = input("E-mail: ").strip()
    password = getpass.getpass("Password: ")
    if getpass.getpass("Password (again): ") != password:
        print("The passwords do not match. The account was not created.")
        return
    if not company or not username or not password:
        print("Company name, username and password cannot be empty. The account was not created.")
        return
    if not EMAIL_PATTERN.match(email):
        print("The e-mail address is not valid. The account was not created.")
        return
    if len(password) < PASSWORD_MIN_LENGTH:
        print("The password must be at least %d characters. The account was not created." % PASSWORD_MIN_LENGTH)
        return

    now = datetime.now().isoformat(timespec="seconds")
    try:
        with Session() as db, db.begin():
            if db.scalar(select(Account.id).where(func.lower(Account.email) == email.lower())):
                print("An account with this e-mail already exists. The account was not created.")
                return
            db.add(Account(username=username, company=company, email=email, created_at=now, email_verified_at=now,
                           **new_password_fields(password)))
    except IntegrityError:
        print("An account with this username already exists. The account was not created.")
        return
    print("Account created:", username)


if __name__ == "__main__":
    main()
