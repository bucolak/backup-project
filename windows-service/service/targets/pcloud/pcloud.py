"""Hedef türü "pcloud": pCloud'daki bir klasör (pcloud_storage.py ile).

Hedef "backup-project/linux-vm" ise ilk klasör (backup-project) kök, kalanı dosyaların önüne eklenir.
Fonksiyonların açıklaması için targets/local.py'nin başına bakın.
"""
import hashlib
import os
from email.utils import parsedate_to_datetime

# Eski sürümlerin makinede tuttuğu token dosyaları: token artık sunucuda, servis açılınca bunları siler
OLD_FILES = ("pcloud_token.json", "pcloud_credentials.json")


def folder_parts(target):
    return [part for part in target.replace("\\", "/").split("/") if part]


def validate(item, svc):
    parts = folder_parts(item["target"])
    if not parts or any(part in (".", "..") for part in parts):
        return svc.err("target.pcloud.invalid_folder", value=repr(item["target"]))
    return None


class Target:
    def __init__(self, job, svc):
        self.svc = svc
        self.parts = folder_parts(job["target"])
        self._storage = None

    def storage(self):
        if self._storage is None:
            from .pcloud_storage import PCloudStorage
            # Token makinede değil sunucuda: şirketin pCloud hesabının erişimi sunucudan istenir (sadece hafızada)
            self._storage = PCloudStorage(self.parts[0], token=self.svc.cloud_token("pcloud"))
        return self._storage

    def remote(self, rel):
        # pCloud API'sindeki tam yol: "/backup-project/linux-vm/2026-11-23_02-00-00/a.txt"
        return "/" + "/".join(self.parts + rel.split("/"))

    def display(self, rel):
        return "pcloud:" + "/".join(self.parts + [rel])

    def check(self):
        # pCloud için yerel hedef klasörü yok; pcloud_storage.py hazır mı ve şirketin pCloud hesabı sunucuda var mı
        try:
            from . import pcloud_storage  # noqa: F401
        except ImportError as error:
            return self.svc.err("target.pcloud.not_ready", error=self.svc.error_info(error))
        try:
            self.svc.cloud_token("pcloud")
        except self.svc.ServiceError as error:
            return self.svc.error_info(error)
        return None

    def save(self, src, rel, info):
        svc = self.svc
        info["status"] = "uploading"

        # Parmak izleri (pCloud bölgesine göre SHA-256 ya da SHA-1 veriyor) yüklenirken hesaplanır: dosya bir kez okunur
        sha256 = hashlib.sha256()
        sha1 = hashlib.sha1()
        size = os.path.getsize(svc.lp(src))

        def on_progress(done):
            info["copied"] = info["size"] * done // size if size else 0   # dosya boyutuna oranlanır

        with svc.HashingReader(src, (sha256, sha1), on_progress) as reader:
            result = self.storage().save(reader, "/".join(self.parts[1:] + rel.split("/")))
            reader.finish()
        info["copied"] = info["size"]

        # Doğrulama: pCloud'un aldığı dosya için hesapladığı hash, bizimkiyle aynı mı?
        info["status"] = "verifying"
        checksums = result["checksums"][0]
        if "sha256" in checksums:
            same = checksums["sha256"].lower() == sha256.hexdigest()
        else:
            same = checksums["sha1"].lower() == sha1.hexdigest()
        if not same:
            raise svc.ServiceError("target.pcloud.verify_failed", target=self.display(rel))
        return sha256.hexdigest(), sha1.hexdigest()

    def verify(self, rel, stored_hash):
        try:
            # pCloud dosyanın hash'ini kendisi hesaplar, indirmeye gerek yok
            sha1 = self.storage().call("checksumfile", {"path": self.remote(rel)})["sha1"]
        except RuntimeError:
            return False   # pCloud'da yok (silinmiş)
        return sha1.lower() == stored_hash

    def exists(self, rel):
        # Her dosya için pCloud'a sormak yavaş olur; Taşı + incremental'da verify zaten pCloud'a bakar
        return True

    def list(self):
        try:
            data = self.storage().call("listfolder", {"path": "/" + "/".join(self.parts), "recursive": 1})
        except RuntimeError:
            return []   # klasör henüz yok
        files = []

        def walk(folder, prefix):
            for item in folder.get("contents", []):
                if item["isfolder"]:
                    walk(item, prefix + item["name"] + "/")
                else:
                    # pCloud tarihi "Tue, 17 Nov 2026 08:00:00 +0000" biçiminde; diğer hedeflerle aynı olsun diye çevrilir
                    modified = parsedate_to_datetime(item["modified"]).astimezone().replace(tzinfo=None)
                    files.append({"path": prefix + item["name"], "size": item["size"],
                                  "modified": modified.isoformat(timespec="seconds")})

        walk(data["metadata"], "")
        return files

    def download(self, rel, dest):
        import requests

        link = self.storage().call("getfilelink", {"path": self.remote(rel)})
        with requests.get("https://" + link["hosts"][0] + link["path"], stream=True, timeout=60) as response:
            response.raise_for_status()
            with open(self.svc.lp(dest), "wb") as f:
                for chunk in response.iter_content(self.svc.CHUNK_SIZE):
                    f.write(chunk)

    def folder_id(self, names):
        """Kök klasörün altındaki klasörü (yoksa oluşturarak) bulur"""
        storage = self.storage()
        parent = storage.root_id
        for name in names:
            parent = storage.get_or_create_folder(name, parent)
        return parent

    def move(self, src, dst, missing_ok=False):
        from .pcloud_storage import PCloudError
        names = dst.split("/")
        try:
            self.storage().call("renamefile", {"path": self.remote(src), "tofolderid": self.folder_id(self.parts[1:] + names[:-1]),
                                               "toname": names[-1]})
        except PCloudError as error:
            if self.has(dst):
                return   # dst var: önceki denemede taşınmış
            if missing_ok and not self.has(src):
                return   # taşınacak dosya yok (korunacak bir şey yok)
            raise error from None

    def has(self, rel):
        from .pcloud_storage import PCloudError
        try:
            self.storage().call("stat", {"path": self.remote(rel)})
            return True
        except PCloudError:
            return False

    def remove_file(self, rel):
        from .pcloud_storage import PCloudError
        try:
            self.storage().call("deletefile", {"path": self.remote(rel)})
        except PCloudError:
            try:
                self.storage().call("stat", {"path": self.remote(rel)})
            except PCloudError:
                return   # dosya zaten yok
            raise

    def remove_folder(self, name):
        from .pcloud_storage import PCloudError
        try:
            self.storage().call("deletefolderrecursive", {"path": self.remote(name)})
        except PCloudError:
            try:
                self.storage().call("listfolder", {"path": self.remote(name)})
            except PCloudError:
                return   # klasör zaten yok
            raise