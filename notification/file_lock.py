"""Dosya kilidi: bildirim API'si ve işçi iki ayrı program olduğu için, aynı JSON dosyasına
aynı anda dokunup birbirinin yazdığını silmesinler diye.

Kullanımı:
    with locked(QUEUE_PATH):
        ... dosyayı oku, değiştir, yaz ...

Dosyaya dokunacak program önce <dosya>.lock dosyasını oluşturur; varsa bekler.
İşi bitince kilit dosyasını siler.
Kilit dosyası 2 dakikadan eskiyse, onu tutan programın çöktüğü kabul edilir ve silinir (bayat kilit).
"""
import os
import time
from contextlib import contextmanager

STALE_SECONDS = 120   # bu kadar saniyeden eski kilit bayat sayılır


@contextmanager
def locked(path):
    lock_path = path + ".lock"
    while True:
        try:
            # O_EXCL: dosya zaten varsa oluşturma, hata ver (iki program aynı anda kilidi alamaz)
            os.close(os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock_path) > STALE_SECONDS:
                    os.remove(lock_path)   # bayat kilit: tutan program çökmüş
                    continue
            except FileNotFoundError:
                continue   # kilit tam o an bırakıldı: tekrar dene
            time.sleep(0.05)
    try:
        yield
    finally:
        os.remove(lock_path)