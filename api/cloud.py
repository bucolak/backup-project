"""Şirketlerin bulut hesaplarının (pCloud, Google Drive) token'ları: sunucuda şifreli durur, makinelere dosya
olarak gitmez. Servis yedek alacağı zaman token'ı API'den ister (/machine/cloud-token/<tür>) ve sadece hafızada tutar.

- Şifreleme: Fernet (AES + bütünlük kontrolü). Anahtar api/cloud.key: ilk kullanımda oluşur, sadece sahibi
  (backupapp) okuyabilir, Git'e girmez. Anahtar silinirse token'lar çözülemez; add_cloud.py ile yeniden eklenir.
- pCloud: token'ın süresi dolmaz; servise asıl token gider ({"api", "access_token"}).
- Google Drive: asıl token (refresh_token) sunucudan hiç çıkmaz. Servise Google'dan alınan 1 saatlik geçici anahtar
  gider ({"access_token", "expires_in"}).
"""
import json
import os
import threading
import time

import requests

KEY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cloud.key")
KINDS = ("pcloud", "gdrive")
TIMEOUT = 15
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

_drive_access = {}   # bulut hesabı id -> (geçici anahtar, son geçerlilik): her istekte Google'a gidilmesin
_drive_lock = threading.Lock()


class CloudError(Exception):
    """Token kullanılamıyor (iptal edilmiş, süresi dolmuş ...) ya da buluta ulaşılamadı. code: dil dosyasındaki kod."""
    def __init__(self, code, **params):
        super().__init__(code)
        self.code = code
        self.params = params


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
    """Token dosyasının içeriği doğru mu, çalışıyor mu? Çalışıyorsa bulut hesabının e-postasını döndürür.
    pCloud: pcloud_auth.py'nin ürettiği pcloud_token.json; Drive: drive_storage.py'nin ürettiği token.json."""
    if kind == "pcloud":
        if not token.get("api") or not token.get("access_token"):
            raise CloudError("cloud.bad_file")
        response = requests.get(token["api"] + "/userinfo", timeout=TIMEOUT,
                                headers={"Authorization": "Bearer " + token["access_token"]})
        data = response.json()
        if data.get("result") != 0:
            raise CloudError("cloud.token_invalid", error=data.get("error", response.status_code))
        return data.get("email")
    if not token.get("refresh_token") or not token.get("client_id") or not token.get("client_secret"):
        raise CloudError("cloud.bad_file")
    access = refresh_drive(token)
    response = requests.get("https://www.googleapis.com/drive/v3/about", params={"fields": "user(emailAddress)"},
                            headers={"Authorization": "Bearer " + access["access_token"]}, timeout=TIMEOUT)
    if response.status_code != 200:
        return None   # anahtar alındı (token çalışıyor) ama e-posta okunamadı: önemli değil
    return response.json().get("user", {}).get("emailAddress")


def refresh_drive(token):
    """Drive'ın asıl token'ıyla (refresh_token) Google'dan 1 saatlik geçici anahtar alır."""
    try:
        response = requests.post(GOOGLE_TOKEN_URL, timeout=TIMEOUT, data={
            "client_id": token["client_id"], "client_secret": token["client_secret"],
            "refresh_token": token["refresh_token"], "grant_type": "refresh_token"})
    except requests.RequestException as error:
        raise CloudError("cloud.unreachable", error=str(error))
    if response.status_code != 200:
        # invalid_grant: token iptal edilmiş ya da süresi dolmuş; yeniden üretilip eklenmeli
        raise CloudError("cloud.token_invalid", error=response.text[:200])
    data = response.json()
    return {"access_token": data["access_token"], "expires_in": int(data.get("expires_in", 3600))}


def machine_token(row):
    """Servise gidecek erişim: pCloud'da asıl token, Drive'da 1 saatlik geçici anahtar (5 dakika payla önbellekte)."""
    token = unseal(row.secret)
    if row.kind == "pcloud":
        return {"kind": "pcloud", "api": token["api"], "access_token": token["access_token"]}
    with _drive_lock:
        cached = _drive_access.get(row.id)
        if cached and cached[1] - time.time() > 300:
            return {"kind": "gdrive", "access_token": cached[0], "expires_in": int(cached[1] - time.time())}
    access = refresh_drive(token)
    with _drive_lock:
        _drive_access[row.id] = (access["access_token"], time.time() + access["expires_in"])
    return {"kind": "gdrive", **access}