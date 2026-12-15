import os
import sys
import threading

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
FOLDER_MIME = "application/vnd.google-apps.folder"
# Drive aynı adla birden fazla klasöre izin verir: bir yedekte dosyalar aynı anda (birkaç thread) yüklenirken her biri
# "tarih klasörü yok" deyip kendi klasörünü açmasın diye klasör bulma/açma tek tek yapılır (yüklemeler yine aynı anda).
FOLDER_LOCK = threading.Lock()


# Hatalar cümle değil kod + değer taşır (servis bunları API'ye böyle gönderir; cümleyi dil dosyası kurar)
class TokenError(RuntimeError):
    """Token yok ya da geçersiz: servis klasöründe bir kere 'python targets/gdrive/drive_storage.py' çalıştırılmalı."""
    code = "target.gdrive.token_invalid"

    def __init__(self):
        super().__init__(self.code)
        self.params = {}


class InvalidPathError(ValueError):
    code = "target.gdrive.invalid_path"

    def __init__(self, path):
        super().__init__(path)
        self.params = {"path": path}


def get_credentials(token_file="token.json", credentials_file="credentials.json", interactive=False):
    creds = None
    if os.path.exists(token_file):
        creds = Credentials.from_authorized_user_file(token_file, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        elif interactive:
            # Sadece elle çalıştırılınca (python targets/gdrive/drive_storage.py): tarayıcıda Google hesabıyla izin verilir
            flow = InstalledAppFlow.from_client_secrets_file(credentials_file, SCOPES)
            creds = flow.run_local_server(port=0)
        else:
            # Servis tarayıcı açamaz: token yoksa ya da geçersizse hata ver
            raise TokenError()
        with open(token_file, "w", encoding="utf-8") as f:
            f.write(creds.to_json())

    return creds


def escape(name):
    return name.replace("\\", "\\\\").replace("'", "\\'")


class DriveStorage:
    def __init__(self, root_name, token_file="token.json", credentials_file="credentials.json", credentials=None):
        # credentials: servis sunucudan aldığı geçici anahtarla verir (makinede token dosyası yok);
        # verilmezse token_file okunur (elle denerken)
        if credentials is None:
            credentials = get_credentials(token_file, credentials_file)
        # Drive'ın tarifi (discovery) kurulumla gelmez, Google'dan alınır: Google'ın yüzlerce servisinin tarif dosyası
        # programla birlikte makineye kopyalanmasın
        self.service = build("drive", "v3", credentials=credentials, static_discovery=False, cache_discovery=False)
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
        with FOLDER_LOCK:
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


    def save_stream(self, reader, goreli_yol, chunk_size, stopping=None):
        """Açık bir dosyayı parçalar halinde yükler (Drive'ın devam ettirilebilir yüklemesi): her parça ayrı istek;
        bir parça kopar ya da Drive geçici hata verirse sadece o parça tekrar gönderilir (5 deneme).
        Yüklenen dosyanın bilgilerini (id, md5Checksum) döndürür."""
        from googleapiclient.http import MediaIoBaseUpload

        parts = goreli_yol.split("/")
        if any(p in ("", ".", "..") for p in parts):
            raise InvalidPathError(goreli_yol)
        parent_id = self.root_id
        for folder_name in parts[:-1]:
            parent_id = self.get_or_create_folder(folder_name, parent_id)

        file_name = parts[-1]
        media = MediaIoBaseUpload(reader, mimetype="application/octet-stream", chunksize=chunk_size, resumable=True)
        existing_id = self.find(file_name, parent_id)
        if existing_id:
            request = self.service.files().update(fileId=existing_id, media_body=media, fields="id, md5Checksum")
        else:
            request = self.service.files().create(body={"name": file_name, "parents": [parent_id]},
                                                  media_body=media, fields="id, md5Checksum")
        response = None
        while response is None:
            if stopping is not None and stopping.is_set():
                raise InterruptedError()   # servis duruyor
            _, response = request.next_chunk(num_retries=5)
        return response


if __name__ == "__main__":
    # Bir kez elle çalıştırılır: tarayıcıda Google hesabıyla izin verilir, token.json servis klasörüne yazılır
    # (bu dosya servis klasörünün targets/gdrive/ klasöründe; servis token'ı servis klasöründe arar)
    folder = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
    get_credentials(os.path.join(folder, "token.json"), os.path.join(folder, "credentials.json"), interactive=True)
    print("token.json created:", folder)
    sys.exit(0)