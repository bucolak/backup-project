"""Sunucunun kendi verisinin günlük yedeği (kullanıcıların yedekleme sisteminden ayrı).

Her çalıştığında:
  1. api/backup.db'nin tutarlı bir kopyası alınır (SQLite'ın kendi yedekleme komutuyla; API çalışırken bile güvenli)
     ve notification/channels.json kopyalanır.
  2. İkisi tek bir sıkıştırılmış dosyada toplanır: server-backup-YYYY-MM-DD_HH-MM.tar.gz
  3. Dosya pCloud'da "server-backups" klasörüne yüklenir.
  4. O klasörde 30 günden eski yedekler silinir (sadece bu betiğin oluşturduğu adlardaki dosyalar).

pCloud bağlantısı: bu klasördeki pcloud_token.json ({"api": "...", "access_token": "..."}; Git'e girmez).
Çalıştırma: systemd zamanlayıcısı (db-backup.timer) her gece; elle: venv/bin/python deploy/db_backup.py
"""
import json
import os
import re
import sqlite3
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timedelta

import requests

DEPLOY_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(DEPLOY_DIR)
DB_PATH = os.path.join(PROJECT_DIR, "api", "backup.db")
CHANNELS_PATH = os.path.join(PROJECT_DIR, "notification", "channels.json")
TOKEN_PATH = os.path.join(DEPLOY_DIR, "pcloud_token.json")
FOLDER_NAME = "server-backups"            # pCloud'da yedeklerin klasörü (kök klasörde)
KEEP_DAYS = 30                            # pCloud'da kaç günlük yedek tutulacak
TIMEOUT = 120                             # pCloud'a bir istekte en fazla kaç saniye beklenir
NAME_RE = re.compile(r"^server-backup-(\d{4}-\d{2}-\d{2})_\d{2}-\d{2}\.tar\.gz$")


def log(message):
    print(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), message, flush=True)


def snapshot_db(target):
    # Çalışan veritabanının tutarlı kopyası (düz kopyalama yazma anına denk gelirse bozuk kopya çıkabilir)
    source = sqlite3.connect(DB_PATH)
    copy = sqlite3.connect(target)
    with copy:
        source.backup(copy)
    copy.close()
    source.close()


def copy_channels(target):
    # channels.json yazılırken okunursa yarım olabilir: geçerli JSON okunana kadar birkaç kez dene
    if not os.path.exists(CHANNELS_PATH):
        return False
    for _ in range(5):
        with open(CHANNELS_PATH, encoding="utf-8") as f:
            text = f.read()
        try:
            json.loads(text)
        except ValueError:
            time.sleep(1)
            continue
        with open(target, "w", encoding="utf-8") as f:
            f.write(text)
        return True
    raise RuntimeError("channels.json okunamadı (geçerli JSON değil)")


class PCloud:
    def __init__(self):
        with open(TOKEN_PATH, encoding="utf-8") as f:
            token = json.load(f)
        self.api = token["api"]
        self.headers = {"Authorization": "Bearer " + token["access_token"]}

    def check(self, response):
        data = response.json()
        if data.get("result") != 0:
            raise RuntimeError("pCloud hatası: %s" % data.get("error"))
        return data

    def call(self, method, params):
        return self.check(requests.get(self.api + "/" + method, params=params, headers=self.headers,
                                       timeout=TIMEOUT))

    def folder(self, name):
        return self.call("createfolderifnotexists", {"folderid": 0, "name": name})["metadata"]["folderid"]

    def upload(self, path, folder_id):
        with open(path, "rb") as f:
            return self.check(requests.post(self.api + "/uploadfile", headers=self.headers, timeout=TIMEOUT,
                                            params={"folderid": folder_id, "nopartial": 1},
                                            files={"file": (os.path.basename(path), f)}))

    def files(self, folder_id):
        return self.call("listfolder", {"folderid": folder_id})["metadata"].get("contents", [])

    def delete(self, file_id):
        self.call("deletefile", {"fileid": file_id})


def main():
    now = datetime.now()
    name = "server-backup-%s.tar.gz" % now.strftime("%Y-%m-%d_%H-%M")
    with tempfile.TemporaryDirectory() as work:
        snapshot_db(os.path.join(work, "backup.db"))
        files = ["backup.db"]
        if copy_channels(os.path.join(work, "channels.json")):
            files.append("channels.json")
        archive = os.path.join(work, name)
        with tarfile.open(archive, "w:gz") as tar:
            for file_name in files:
                tar.add(os.path.join(work, file_name), arcname=file_name)
        log("Yedek hazır: %s (%.1f KB; %s)" % (name, os.path.getsize(archive) / 1024, ", ".join(files)))

        pcloud = PCloud()
        folder_id = pcloud.folder(FOLDER_NAME)
        pcloud.upload(archive, folder_id)
        log("pCloud'a yüklendi: %s/%s" % (FOLDER_NAME, name))

    # Eski yedekler: sadece bu betiğin adlandırdığı dosyalar, tarihi KEEP_DAYS günden eski olanlar
    limit = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    for item in pcloud.files(folder_id):
        match = NAME_RE.match(item.get("name", ""))
        if not item.get("isfolder") and match and match.group(1) < limit:
            pcloud.delete(item["fileid"])
            log("Eski yedek silindi: %s" % item["name"])


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        log("Yedek alınamadı: %s" % error)
        sys.exit(1)   # systemd çalışmayı "failed" olarak işaretlesin
