"""SQLAlchemy'den önceki backup.db'yi yeni tablo yapısına taşır (tek seferlik). API kapalıyken, api klasöründe:

    python convert_old_db.py

1. backup.db'nin adı backup.db.old yapılır (eski hâli yedek olarak kalır, silinmez)
2. "alembic upgrade head" ile boş bir backup.db yeni yapıyla oluşturulur
3. Bütün satırlar eski dosyadan yenisine kopyalanır (numaralar/id'ler aynı kalır)

Veritabanı zaten Alembic ile oluşturulmuşsa (alembic_version tablosu varsa) hiçbir şey yapmaz.
"""
import os
import sqlite3
import sys

from alembic import command
from alembic.config import Config

from models import DB_PATH, Base

HERE = os.path.dirname(os.path.abspath(__file__))
OLD_PATH = DB_PATH + ".old"


def main():
    if not os.path.exists(DB_PATH):
        sys.exit("backup.db yok: taşınacak bir şey yok. Yeni kurulumda 'alembic upgrade head' çalıştır.")
    if os.path.exists(OLD_PATH):
        sys.exit("backup.db.old zaten var: önceki taşıma yarım kalmış olabilir, önce kontrol et.")
    check = sqlite3.connect(DB_PATH)
    migrated = check.execute("SELECT 1 FROM sqlite_master WHERE name = 'alembic_version'").fetchone()
    check.close()
    if migrated:
        sys.exit("backup.db zaten yeni yapıda (Alembic ile oluşturulmuş): bir şey yapılmadı.")

    os.rename(DB_PATH, OLD_PATH)
    command.upgrade(Config(os.path.join(HERE, "alembic.ini")), "head")

    connection = sqlite3.connect(DB_PATH)
    connection.execute("ATTACH DATABASE ? AS old", (OLD_PATH,))
    old_tables = {row[0] for row in connection.execute("SELECT name FROM old.sqlite_master WHERE type = 'table'")}
    with connection:
        # Tablolar bağımlılık sırasıyla (önce jobs, sonra ona bağlı olanlar) kopyalanır
        for table in Base.metadata.sorted_tables:
            if table.name not in old_tables:
                continue
            old_columns = {row[1] for row in connection.execute("PRAGMA old.table_info(%s)" % table.name)}
            columns = ", ".join(c.name for c in table.columns if c.name in old_columns)
            connection.execute("INSERT INTO main.%s (%s) SELECT %s FROM old.%s" % (table.name, columns, columns, table.name))
            count = connection.execute("SELECT COUNT(*) FROM main.%s" % table.name).fetchone()[0]
            print("%-18s %d satır" % (table.name, count))
    connection.close()
    print("Tamam. Eski dosya backup.db.old olarak duruyor; her şey çalışınca silebilirsin.")


if __name__ == "__main__":
    main()
