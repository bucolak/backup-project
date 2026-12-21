"""Şirketlerin bulut hesaplarının token'ları: sunucuda şifreli durur, makinelere dosya olarak gitmez. Servis yedek
alacağı zaman token'ı API'den ister (/machine/cloud-token/<tür>) ve sadece hafızada tutar.

- Hangi türler bulut hesabı ister: targets.json'da "cloud_account": true olanlar. Türe özel işler (token'ı kontrol
  etmek, servise ne verileceği) türün kendi dosyasında: targets/<tür>.py. Bu dosya hiçbir türü tanımaz.
- Şifreleme: Fernet (AES + bütünlük kontrolü). Anahtar api/cloud.key: ilk kullanımda oluşur, sadece sahibi
  (backupapp) okuyabilir, Git'e girmez. Anahtar silinirse token'lar çözülemez; add_cloud.py ile yeniden eklenir.
"""
import importlib
import json
import os
import threading
import time

API_DIR = os.path.dirname(os.path.abspath(__file__))
KEY_PATH = os.path.join(API_DIR, "cloud.key")
TARGETS_PATH = os.path.join(API_DIR, "targets.json")
TIMEOUT = 15   # buluta yapılan isteklerin bekleme süresi (saniye); tür dosyaları kullanır

_access = {}   # bulut hesabı id -> (servise verilen geçici anahtar, son geçerlilik): her istekte buluta gidilmesin
_access_lock = threading.Lock()


class CloudError(Exception):
    """Token kullanılamıyor (dosya yanlış, iptal edilmiş ...) ya da buluta ulaşılamadı. code: cloud.bad_file,
    cloud.token_invalid, cloud.unreachable."""
    def __init__(self, code, **params):
        super().__init__(code)
        self.code = code
        self.params = params


def cloud_kinds():
    """Bulut hesabı isteyen hedef türleri (targets.json'da "cloud_account": true olanlar)"""
    with open(TARGETS_PATH, encoding="utf-8") as f:
        types = json.load(f)
    return sorted(name for name, info in types.items() if info.get("cloud_account"))


def kind_module(kind):
    """Türün sunucu tarafı: "pcloud" -> targets/pcloud.py"""
    return importlib.import_module("targets." + kind)


def cipher():
    from cryptography.fernet import Fernet
    if not os.path.exists(KEY_PATH):
        # Sadece sahibi okuyup yazabilsin (600)
        descriptor = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as f:
            f.write(Fernet.generate_key())
    with open(KEY_PATH, "rb") as f:
        return Fernet(f.read().strip())


def seal(data):
    """Token (sözlük) -> veritabanına yazılacak şifreli yazı"""
    return cipher().encrypt(json.dumps(data).encode("utf-8")).decode("ascii")


def unseal(text):
    return json.loads(cipher().decrypt(text.encode("ascii")).decode("utf-8"))


def check_token(kind, token):
    """add_cloud.py: token dosyası doğru mu, çalışıyor mu? Çalışıyorsa bulut hesabının e-postası (ya da None)."""
    return kind_module(kind).check(token)


def machine_token(row):
    """Servise gidecek erişim (türün dosyası belirler). Geçici anahtarsa (expires_in) süresi dolmadan 5 dakika
    öncesine kadar hafızadan verilir."""
    with _access_lock:
        cached = _access.get(row.id)
        if cached and cached[1] - time.time() > 300:
            return dict(cached[0], kind=row.kind, expires_in=int(cached[1] - time.time()))
    access = kind_module(row.kind).access(unseal(row.secret))
    if "expires_in" in access:
        with _access_lock:
            _access[row.id] = (access, time.time() + access["expires_in"])
    return dict(access, kind=row.kind)


def open_file(row, target, rel):
    """Geri yükle: dosyayı makineye sormadan buluttan akış halinde açar (türün open_file'ı). Geçici anahtar
    machine_token gibi hafızadan gelir."""
    access = machine_token(row)
    return kind_module(row.kind).open_file(access, target, rel)
