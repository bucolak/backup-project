from datetime import datetime, timedelta

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
FOLDER_MIME = "application/vnd.google-apps.folder"


# Hatalar cümle değil kod + değer taşır (servis bunları API'ye böyle gönderir; cümleyi dil dosyası kurar)
class InvalidPathError(ValueError):
    code = "target.gdrive.invalid_path"

    def __init__(self, path):
        super().__init__(path)
        self.params = {"path": path}


def make_credentials(get_token):
    """Drive'ın erişimi: sunucudan gelen 1 saatlik anahtar (diske yazılmaz).
    get_token(fresh) -> {"access_token", "expires_in"}; süresi dolunca Google kütüphanesi yenisini buradan ister."""
    def expiry(token):
        # Google kütüphanesi saat dilimi olmayan UTC zamanı bekler
        return datetime.utcnow() + timedelta(seconds=int(token.get("expires_in", 3600)))

    def refresh_handler(request, scopes):
        token = get_token(True)
        return token["access_token"], expiry(token)

    token = get_token(False)
    return Credentials(token=token["access_token"], expiry=expiry(token), scopes=SCOPES,
                       refresh_handler=refresh_handler)


def escape(name):
    return name.replace("\\", "\\\\").replace("'", "\\'")


class DriveStorage:
    def __init__(self, root_name, get_token):
        self.service = build("drive", "v3", credentials=make_credentials(get_token))
        self.root_id = self.get_or_create_folder(root_name, "root")

    def find(self, name, parent_id, mime=None):
        query = f"name = '{escape(name)}' and '{parent_id}' in parents and trashed = false"
        if mime:
            query += f" and mimeType = '{mime}'"
        result = self.service.files().list(q=query, fields="files(id)").execute()
        files = result.get("files", [])
        if files:
            return files[0]["id"]
        return None

    def get_or_create_folder(self, name, parent_id):
        folder_id = self.find(name, parent_id, FOLDER_MIME)
        if folder_id:
            return folder_id
        body = {"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]}
        folder = self.service.files().create(body=body, fields="id").execute()
        return folder["id"]

    def save(self, temp_path, goreli_yol):
        parts = goreli_yol.split("/")
        if any(p in ("", ".", "..") for p in parts):
            raise InvalidPathError(goreli_yol)

        parent_id = self.root_id
        for folder_name in parts[:-1]:
            parent_id = self.get_or_create_folder(folder_name, parent_id)

        file_name = parts[-1]
        media = MediaFileUpload(temp_path, resumable=True)
        existing_id = self.find(file_name, parent_id)

        # Doğrulama için Drive'ın yüklenen dosya için hesapladığı md5'i de döndür
        if existing_id:
            return self.service.files().update(fileId=existing_id, media_body=media,
                                               fields="id, md5Checksum").execute()
        body = {"name": file_name, "parents": [parent_id]}
        return self.service.files().create(body=body, media_body=media, fields="id, md5Checksum").execute()