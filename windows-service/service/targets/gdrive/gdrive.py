"""Hedef türü "gdrive": Google Drive'daki bir klasör (drive_storage.py ile).

Hedef "backup-project/linux-vm" ise ilk klasör (backup-project) kök, kalanı dosyaların önüne eklenir.
Fonksiyonların açıklaması için targets/local.py'nin başına bakın.
"""
import hashlib
import os
from datetime import datetime, timedelta, timezone

FOLDER_MIME = "application/vnd.google-apps.folder"

# Eski sürümlerin makinede tuttuğu token dosyaları: token artık sunucuda, servis açılınca bunları siler
OLD_FILES = ("token.json", "credentials.json")


def folder_parts(target):
    return [part for part in target.replace("\\", "/").split("/") if part]


def validate(item, svc):
    parts = folder_parts(item["target"])
    if not parts or any(part in (".", "..") for part in parts):
        return svc.err("target.gdrive.invalid_folder", value=repr(item["target"]))
    return None


class Target:
    def __init__(self, job, svc):
        self.svc = svc
        self.parts = folder_parts(job["target"])
        self._storage = None

    def credentials(self):
        """Token makinede değil sunucuda: sunucu 1 saatlik geçici anahtar verir (sadece hafızada). Süresi dolunca
        Google kütüphanesi refresh'i çağırır, yenisi sunucudan istenir."""
        from google.oauth2.credentials import Credentials

        def expiry(token):
            # Google kütüphanesi zamanı saat dilimsiz UTC ister
            return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=token["expires_in"])

        def refresh(request, scopes):
            token = self.svc.cloud_token("gdrive", fresh=True)
            return token["access_token"], expiry(token)

        token = self.svc.cloud_token("gdrive")
        return Credentials(token["access_token"], expiry=expiry(token), refresh_handler=refresh)

    def storage(self):
        if self._storage is None:
            from .drive_storage import DriveStorage
            self._storage = DriveStorage(self.parts[0], credentials=self.credentials())
        return self._storage

    def find(self, names):
        """Kök klasörün altındaki yolu (klasörler + son ad) oluşturmadan bulur; yoksa None."""
        storage = self.storage()
        parent = storage.root_id
        for name in names[:-1]:
            parent = storage.find(name, parent, FOLDER_MIME)
            if not parent:
                return None
        return storage.find(names[-1], parent) if names else parent

    def display(self, rel):
        return "gdrive:" + "/".join(self.parts + [rel])

    def check(self):
        # Google Drive için yerel hedef klasörü yok; drive_storage.py hazır mı ve şirketin Drive hesabı sunucuda var mı
        try:
            from . import drive_storage  # noqa: F401
        except ImportError as error:
            return self.svc.err("target.gdrive.not_ready", error=self.svc.error_info(error))
        try:
            self.svc.cloud_token("gdrive")
        except self.svc.ServiceError as error:
            return self.svc.error_info(error)
        return None

    def save(self, src, rel, info):
        svc = self.svc
        info["status"] = "uploading"

        # Parmak izleri (Drive md5 veriyor) yüklenirken hesaplanır: dosya bir kez okunur
        sha256 = hashlib.sha256()
        md5 = hashlib.md5()
        size = os.path.getsize(svc.lp(src))

        def on_progress(done):
            info["copied"] = info["size"] * done // size if size else 0   # dosya boyutuna oranlanır

        # Dosya boyutuna göre parçalarla, devam ettirilebilir yükleme: kopan parça tekrar gönderilir
        with svc.HashingReader(src, (sha256, md5), on_progress) as reader:
            result = self.storage().save_stream(reader, "/".join(self.parts[1:] + rel.split("/")),
                                                svc.upload_chunk_size(size), svc.stopping)
            reader.finish()
        info["copied"] = info["size"]

        # Doğrulama: Drive'ın aldığı dosya için hesapladığı md5, bizimkiyle aynı mı?
        info["status"] = "verifying"
        if result.get("md5Checksum", "").lower() != md5.hexdigest():
            raise svc.ServiceError("target.gdrive.verify_failed", target=self.display(rel))
        return sha256.hexdigest(), md5.hexdigest()

    def verify(self, rel, stored_hash):
        file_id = self.find(self.parts[1:] + rel.split("/"))
        if not file_id:
            return False   # Drive'da yok (silinmiş)
        # Drive dosyanın md5'ini kendisi hesaplar, indirmeye gerek yok
        md5 = self.storage().service.files().get(fileId=file_id, fields="md5Checksum").execute().get("md5Checksum", "")
        return md5.lower() == stored_hash

    def exists(self, rel):
        # Her dosya için Drive'a sormak yavaş olur; Taşı + incremental'da verify zaten Drive'a bakar
        return True

    def list(self):
        storage = self.storage()
        folder_id = self.find(self.parts[1:]) if len(self.parts) > 1 else storage.root_id
        files = []
        if not folder_id:
            return files   # klasör henüz yok

        def walk(parent_id, prefix):
            page = None
            while True:
                result = storage.service.files().list(
                    q="'%s' in parents and trashed = false" % parent_id, pageToken=page, pageSize=1000,
                    fields="nextPageToken, files(id, name, mimeType, size, modifiedTime)").execute()
                for item in result.get("files", []):
                    if item["mimeType"] == FOLDER_MIME:
                        walk(item["id"], prefix + item["name"] + "/")
                    else:
                        # Drive tarihi "2026-11-21T19:00:00.000Z" (UTC) biçiminde; diğer hedeflerle aynı olsun diye çevrilir
                        modified = datetime.fromisoformat(item["modifiedTime"].replace("Z", "+00:00"))
                        files.append({"path": prefix + item["name"], "size": int(item.get("size") or 0),
                                      "modified": modified.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")})
                page = result.get("nextPageToken")
                if not page:
                    return

        walk(folder_id, "")
        return files

    def download(self, rel, dest):
        from googleapiclient.http import MediaIoBaseDownload

        file_id = self.find(self.parts[1:] + rel.split("/"))
        if not file_id:
            raise self.svc.ServiceError("target.gdrive.not_found", path=rel)
        with open(self.svc.lp(dest), "wb") as f:
            downloader = MediaIoBaseDownload(f, self.storage().service.files().get_media(fileId=file_id),
                                             chunksize=self.svc.CHUNK_SIZE)
            done = False
            while not done:
                _, done = downloader.next_chunk()

    def move(self, src, dst, missing_ok=False):
        storage = self.storage()
        file_id = self.find(self.parts[1:] + src.split("/"))
        if not file_id:
            if missing_ok or self.find(self.parts[1:] + dst.split("/")):
                return   # önceki denemede taşınmış (ya da taşınacak dosya yok)
            raise self.svc.ServiceError("target.gdrive.not_found", path=src)
        parent = storage.root_id
        for name in self.parts[1:] + dst.split("/")[:-1]:
            parent = storage.get_or_create_folder(name, parent)
        old = storage.service.files().get(fileId=file_id, fields="parents").execute().get("parents", [])
        # Ad da değişebilir (tarihsiz işte eski sürüm: list.bak -> list~2026-12-27_02-00-00.bak)
        storage.service.files().update(fileId=file_id, addParents=parent, removeParents=",".join(old),
                                       body={"name": dst.split("/")[-1]}, fields="id").execute()

    def has(self, rel):
        return self.find(self.parts[1:] + rel.split("/")) is not None

    def remove_file(self, rel):
        file_id = self.find(self.parts[1:] + rel.split("/"))
        if file_id:
            self.storage().service.files().delete(fileId=file_id).execute()   # kalıcı silinir (yer açılsın)

    def remove_folder(self, name):
        folder_id = self.find(self.parts[1:] + [name])
        if folder_id:
            # Klasör içindekilerle kalıcı silinir (çöp kutusuna gitmez: yer açılsın). drive.file izniyle sadece
            # SuperBackup'ın oluşturduğu klasörler silinebilir.
            self.storage().service.files().delete(fileId=folder_id).execute()