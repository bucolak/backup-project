"""SuperBackup ikonu (build\\superbackup.ico): build.bat çalıştırır. Kurulum dosyasının, servisin, tepsi programının
ve Ayarlar > Uygulamalar'daki kaydın ikonu. Çizim tray.py'deki tepsi ikonuyla aynı (mavi yuvarlak köşeli kare,
içinde "S"): ikon tek yerde tanımlı."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tray"))
from tray import icon_image  # noqa: E402

path = os.path.join(HERE, "build", "superbackup.ico")
os.makedirs(os.path.dirname(path), exist_ok=True)
# Windows ikonun her boyutunu dosyada arar (görev çubuğu 16-32, gezgin 48-256)
icon_image(256).save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print(path)