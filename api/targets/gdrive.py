"""Google Drive: token dosyası drive_storage.py'nin ürettiği token.json (refresh_token, client_id, client_secret ...).
Asıl token (refresh_token) sunucudan hiç çıkmaz; servise Google'dan alınan 1 saatlik geçici anahtar gider."""
import requests

from cloud import TIMEOUT, CloudError

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"


def check(token):
    if not token.get("refresh_token") or not token.get("client_id") or not token.get("client_secret"):
        raise CloudError("cloud.bad_file")
    key = access(token)
    try:
        response = requests.get("https://www.googleapis.com/drive/v3/about", params={"fields": "user(emailAddress)"},
                                headers={"Authorization": "Bearer " + key["access_token"]}, timeout=TIMEOUT)
    except requests.RequestException:
        return None   # anahtar alındı (token çalışıyor) ama e-posta okunamadı: önemli değil
    if response.status_code != 200:
        return None
    return response.json().get("user", {}).get("emailAddress")


def access(token):
    """Asıl token'la (refresh_token) Google'dan 1 saatlik geçici anahtar alır."""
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


DRIVE_FILES = "https://www.googleapis.com/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"


def open_file(access, target, rel):
    """Dosyayı Drive'dan akış halinde açar. Yol, servisin yaptığı gibi klasör klasör bulunur: hedefin ilk klasörü
    Drive'ın kökünde, kalanı onun altında."""
    headers = {"Authorization": "Bearer " + access["access_token"]}
    names = [p for p in target.replace("\\", "/").split("/") if p] + rel.split("/")

    def find(name, parent, folder):
        escaped = name.replace("\\", "\\\\").replace("'", "\\'")
        query = f"name = '{escaped}' and '{parent}' in parents and trashed = false"
        if folder:
            query += f" and mimeType = '{FOLDER_MIME}'"
        try:
            response = requests.get(DRIVE_FILES, params={"q": query, "fields": "files(id)"}, headers=headers,
                                    timeout=TIMEOUT)
        except requests.RequestException as error:
            raise CloudError("cloud.unreachable", error=str(error))
        if response.status_code == 401:
            raise CloudError("cloud.token_invalid", error=response.text[:200])
        if response.status_code != 200:
            raise CloudError("cloud.unreachable", error=response.text[:200])
        files = response.json().get("files", [])
        if not files:
            raise CloudError("cloud.not_found", path=rel)
        return files[0]["id"]

    parent = "root"
    for name in names[:-1]:
        parent = find(name, parent, True)
    file_id = find(names[-1], parent, False)
    try:
        response = requests.get(DRIVE_FILES + "/" + file_id, params={"alt": "media"}, headers=headers, stream=True,
                                timeout=(TIMEOUT, 120))
        response.raise_for_status()
    except requests.RequestException as error:
        raise CloudError("cloud.unreachable", error=str(error))
    return response


# ---------------- Silinme izleme (watcher.py) ----------------
# Olaylar ortak biçimde döner: {"type": "delete", "id"} ya da {"type": "upsert", "id", "name", "parent", "folder"}.
# drive.file izniyle sadece uygulamanın oluşturduğu dosyalar görünür: yedeklerin hepsi bunlar.
DRIVE_CHANGES = "https://www.googleapis.com/drive/v3/changes"


def _get(access, url, params):
    try:
        response = requests.get(url, params=params, headers={"Authorization": "Bearer " + access["access_token"]},
                                timeout=(TIMEOUT, 120))
    except requests.RequestException as error:
        raise CloudError("cloud.unreachable", error=str(error))
    if response.status_code == 401:
        raise CloudError("cloud.token_invalid", error=response.text[:200])
    if response.status_code != 200:
        raise CloudError("cloud.unreachable", error=response.text[:200])
    return response.json()


def watch_list(access, target):
    """Hedefin altındaki her şey: {kimlik: (hedefin içindeki yol, klasör mü)}. Hedef klasörü yoksa boş."""
    parent = "root"
    for name in [p for p in target.replace("\\", "/").split("/") if p]:
        escaped = name.replace("\\", "\\\\").replace("'", "\\'")
        found = _get(access, DRIVE_FILES, {"q": f"name = '{escaped}' and '{parent}' in parents and trashed = false"
                                                f" and mimeType = '{FOLDER_MIME}'", "fields": "files(id)"}).get("files")
        if not found:
            return {}
        parent = found[0]["id"]
    items = {parent: ("", True)}
    folders = [(parent, "")]
    while folders:
        folder_id, rel = folders.pop()
        token = None
        while True:
            params = {"q": f"'{folder_id}' in parents and trashed = false", "pageSize": 1000,
                      "fields": "nextPageToken, files(id, name, mimeType)"}
            if token:
                params["pageToken"] = token
            page = _get(access, DRIVE_FILES, params)
            for f in page.get("files", []):
                child = (rel + "/" if rel else "") + f["name"]
                folder = f.get("mimeType") == FOLDER_MIME
                items[f["id"]] = (child, folder)
                if folder:
                    folders.append((f["id"], child))
            token = page.get("nextPageToken")
            if not token:
                break
    return items


def watch_cursor(access):
    return _get(access, DRIVE_CHANGES + "/startPageToken", {})["startPageToken"]


def watch_changes(access, cursor, wait=30):
    """cursor'dan sonraki değişiklikler ve yeni cursor. Drive bekletmez: izleyici 30 saniyede bir sorar."""
    events = []
    token = cursor
    while True:
        page = _get(access, DRIVE_CHANGES, {"pageToken": token, "includeRemoved": "true", "pageSize": 1000,
                                            "fields": "nextPageToken, newStartPageToken, "
                                                      "changes(removed, fileId, file(name, parents, trashed, mimeType))"})
        for change in page.get("changes", []):
            f = change.get("file") or {}
            if change.get("removed") or f.get("trashed"):
                events.append({"type": "delete", "id": change["fileId"]})
            else:
                events.append({"type": "upsert", "id": change["fileId"], "name": f.get("name"),
                               "folder": f.get("mimeType") == FOLDER_MIME, "parent": (f.get("parents") or [None])[0]})
        if page.get("nextPageToken"):
            token = page["nextPageToken"]
            continue
        return events, page.get("newStartPageToken", token)
