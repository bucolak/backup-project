# Alembic her komutta bu dosyayı çalıştırır: hangi veritabanına bağlanacağını ve tabloların
# olması gereken hâlini (models.py) buradan öğrenir.
from logging.config import fileConfig

from alembic import context

from models import Base, engine

if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name)

with engine.connect() as connection:
    if engine.dialect.name == "sqlite":
        # Migration sırasında yabancı anahtar kuralları kapalı: SQLite'ta tablo yeniden kurulurken eski tablo
        # silinir; kurallar açık olsaydı ona bağlı satırlar da (ON DELETE CASCADE) silinirdi.
        connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
        connection.commit()   # bu komutun açtığı işlem kapansın: migration'lar kendi işlemlerinde çalışıp kaydedilsin
    # render_as_batch: SQLite sütun silmeyi/değiştirmeyi doğrudan yapamaz; Alembic tabloyu yeni yapıyla
    # baştan kurup verileri taşır. PostgreSQL'de normal ALTER TABLE kullanılır.
    context.configure(connection=connection, target_metadata=Base.metadata,
                      render_as_batch=engine.dialect.name == "sqlite")
    with context.begin_transaction():
        context.run_migrations()
