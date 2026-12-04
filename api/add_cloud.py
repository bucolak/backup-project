"""Sunucuda bir şirketin bulut hesabını ekler, değiştirir, siler ya da listeler. (v2'de bu iş admin hesabından
panelle yapılacak.) API'nin klasöründe, API'yi çalıştıran kullanıcıyla çalıştırılır (token'ları şifreleyen anahtar
dosyası cloud.key ona ait):

    cd /opt/backup-project/api
    sudo -u backupapp ../venv/bin/python add_cloud.py list
    sudo -u backupapp ../venv/bin/python add_cloud.py add <username> <type> <token file>
    sudo -u backupapp ../venv/bin/python add_cloud.py delete <username> <type>

<type>: bulut hesabı isteyen hedef türlerinden biri (targets.json'da "cloud_account": true olanlar; list gösterir).
Token dosyası türün kendi aracıyla üretilir (örneğin pCloud için pcloud_auth.py). Dosya eklenmeden önce denenir
(türün sunucu dosyası targets/<tür>.py kontrol eder). Eklendikten sonra veritabanında şifreli durur: sunucudaki
dosyayı sil (rm), makinelere de koyma. Şirketin o türden hesabı zaten varsa yenisiyle değiştirilir.
O hesabı kullanan iş varsa hesap silinmez: önce işler silinir ya da başka bir hedef türüne alınır.
"""
import json
import sys
from datetime import datetime

from sqlalchemy import delete, select

from cloud import CloudError, check_token, cloud_kinds, seal
from models import Account, CloudAccount, Job, Machine, Session

USAGE = __doc__.split("\n\n")[1]


def find_account(db, username):
    account = db.scalar(select(Account).where(Account.username == username))
    if account is None:
        sys.exit("No account with the username '%s'. See the accounts with: add_cloud.py list" % username)
    return account


def check_kind(kind):
    if kind not in cloud_kinds():
        sys.exit("'%s' is not a cloud type. Cloud types: %s" % (kind, ", ".join(cloud_kinds())))


def add(username, kind, path):
    check_kind(kind)
    try:
        with open(path, encoding="utf-8-sig") as f:
            token = json.load(f)
    except (OSError, ValueError) as error:
        sys.exit("Could not read the token file: %s" % error)
    try:
        email = check_token(kind, token)
    except CloudError as error:
        sys.exit("The token does not work (%s): %s" % (error.code, error.params))
    with Session() as db, db.begin():
        account = find_account(db, username)
        # Varsa eskisi silinip yenisi eklenir (yeni numarayla: API'nin hafızasındaki eski geçici anahtar kullanılmasın)
        db.execute(delete(CloudAccount).where(CloudAccount.account_id == account.id, CloudAccount.kind == kind))
        db.add(CloudAccount(account_id=account.id, kind=kind, name=email, secret=seal(token),
                            created_at=datetime.now().isoformat(timespec="seconds")))
    print("Added: %s -> %s (%s). Now delete the file: rm %s" % (username, kind, email or "e-mail unknown", path))


def remove(username, kind):
    check_kind(kind)
    with Session() as db, db.begin():
        account = find_account(db, username)
        # Bu hesabı kullanan işler (şirketin makinelerinde hedef türü bu olanlar) varsa silinmez
        jobs = db.execute(select(Machine.name, Job.source, Job.target).join(Machine, Job.machine_id == Machine.id)
                          .where(Machine.account_id == account.id, Job.target_type == kind)).all()
        if jobs:
            lines = "\n".join("  %s: %s -> %s" % tuple(job) for job in jobs)
            sys.exit("Not deleted: these jobs use this %s account. Delete them or change their target in the "
                     "panel first, then delete the account.\n%s" % (kind, lines))
        count = db.execute(delete(CloudAccount).where(CloudAccount.account_id == account.id,
                                                      CloudAccount.kind == kind)).rowcount
    print("Deleted." if count else "There was no %s account for %s." % (kind, username))


def show():
    with Session() as db:
        accounts = db.scalars(select(Account).order_by(Account.username)).all()
        clouds = db.scalars(select(CloudAccount)).all()
    print("Cloud types: %s" % ", ".join(cloud_kinds()))
    for account in accounts:
        mine = ["%s (%s, %s)" % (c.kind, c.name or "e-mail unknown", c.created_at)
                for c in clouds if c.account_id == account.id]
        print("%-20s %s" % (account.username, ", ".join(mine) or "-"))


def main(args):
    if args[:1] == ["list"] and len(args) == 1:
        show()
    elif args[:1] == ["add"] and len(args) == 4:
        add(args[1], args[2], args[3])
    elif args[:1] == ["delete"] and len(args) == 3:
        remove(args[1], args[2])
    else:
        sys.exit(USAGE)


if __name__ == "__main__":
    main(sys.argv[1:])