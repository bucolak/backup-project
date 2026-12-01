"""SuperBackup ikonu (superbackup.ico): build.bat çalıştırır. Kurulum dosyasının, servisin ve tepsi programının
ikonu. Tepsideki ikon tray.py'de aynı şekilde çizilir (mavi yuvarlak köşeli kare, içinde "S")."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tray"))
from tray import icon_image  # noqa: E402

path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build", "superbackup.ico")
os.makedirs(os.path.dirname(path), exist_ok=True)
icon_image(256).save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print(path)