"""pCloud: token dosyası pcloud_auth.py'nin ürettiği pcloud_token.json ({"api", "access_token"}).
Token'ın süresi dolmaz; servise asıl token gider (servis sadece hafızasında tutar)."""
import requests

from cloud import TIMEOUT, CloudError


def check(token):
    if not token.get("api") or not token.get("access_token"):
        raise CloudError("cloud.bad_file")
    try:
        response = requests.get(token["api"] + "/userinfo", timeout=TIMEOUT,
                                headers={"Authorization": "Bearer " + token["access_token"]})
        data = response.json()
    except (requests.RequestException, ValueError) as error:
        raise CloudError("cloud.unreachable", error=str(error))
    if data.get("result") != 0:
        raise CloudError("cloud.token_invalid", error=data.get("error", response.status_code))
    return data.get("email")


def access(token):
    return {"api": token["api"], "access_token": token["access_token"]}


def open_file(access, target, rel):
    """Dosyayı pCloud'dan akış halinde açar (servisin download'ı gibi: getfilelink -> indirme adresi)"""
    path = "/" + "/".join([p for p in target.replace("\\", "/").split("/") if p] + rel.split("/"))
    headers = {"Authorization": "Bearer " + access["access_token"]}
    try:
        link = requests.get(access["api"] + "/getfilelink", params={"path": path}, headers=headers, timeout=TIMEOUT).json()
    except (requests.RequestException, ValueError) as error:
        raise CloudError("cloud.unreachable", error=str(error))
    if link.get("result") in (2002, 2009):   # klasör ya da dosya yok
        raise CloudError("cloud.not_found", path=rel)
    if link.get("result") in (1000, 2000, 2094, 2095):   # giriş gerekli / token geçersiz
        raise CloudError("cloud.token_invalid", error=link.get("error"))
    if link.get("result") != 0:
        raise CloudError("cloud.unreachable", error=link.get("error"))
    try:
        response = requests.get("https://" + link["hosts"][0] + link["path"], stream=True, timeout=(TIMEOUT, 120))
        response.raise_for_status()
    except requests.RequestException as error:
        raise CloudError("cloud.unreachable", error=str(error))
    return response


# ---------------- Silinme izleme (watcher.py) ----------------
# Olaylar ortak biçimde döner: {"type": "delete", "id"} ya da {"type": "upsert", "id", "name", "parent", "folder"}.
# Kimlikler pCloud'da dosya ve klasör için ayrı sayılardır: "f123" (dosya), "d45" (klasör) diye ayrılır.
def _call(access, method, params, timeout=TIMEOUT):
    try:
        response = requests.get(access["api"] + "/" + method, params=params, timeout=timeout,
                                headers={"Authorization": "Bearer " + access["access_token"]})
        data = response.json()
    except requests.Timeout:
        raise
    except (requests.RequestException, ValueError) as error:
        raise CloudError("cloud.unreachable", error=str(error))
    if data.get("result") in (1000, 2000, 2094, 2095):
        raise CloudError("cloud.token_invalid", error=data.get("error"))
    return data


def watch_list(access, target):
    """Hedefin altındaki her şey: {kimlik: (hedefin içindeki yol, klasör mü)}. Hedef klasörü yoksa boş."""
    path = "/" + "/".join(p for p in target.replace("\\", "/").split("/") if p)
    data = _call(access, "listfolder", {"path": path, "recursive": 1}, timeout=(TIMEOUT, 300))
    if data.get("result") in (2002, 2005):   # klasör yok
        return {}
    if data.get("result") != 0:
        raise CloudError("cloud.unreachable", error=data.get("error"))
    items = {}

    def walk(meta, rel):
        key = ("d%s" % meta["folderid"]) if meta.get("isfolder") else ("f%s" % meta["fileid"])
        items[key] = (rel, bool(meta.get("isfolder")))
        for child in meta.get("contents") or []:
            walk(child, (rel + "/" if rel else "") + child["name"])

    walk(data["metadata"], "")
    return items


def watch_cursor(access):
    """Değişiklik akışının şu anki yeri (bundan sonraki olaylar izlenir)"""
    data = _call(access, "diff", {"last": 0})
    if data.get("result") != 0:
        raise CloudError("cloud.unreachable", error=data.get("error"))
    return str(data["diffid"])


def watch_changes(access, cursor, wait=60):
    """cursor'dan sonraki olaylar ve yeni cursor. Olay yoksa pCloud bağlantıyı en fazla wait saniye bekletir
    (block): silme olduğu an cevap gelir."""
    try:
        data = _call(access, "diff", {"diffid": cursor, "block": 1, "limit": 2000}, timeout=(TIMEOUT, wait))
    except requests.Timeout:
        return [], cursor   # bu sürede olay yok
    if data.get("result") != 0:
        raise CloudError("cloud.unreachable", error=data.get("error"))
    events = []
    for entry in data.get("entries") or []:
        meta = entry.get("metadata") or {}
        folder = bool(meta.get("isfolder"))
        key = ("d%s" % meta.get("folderid")) if folder else ("f%s" % meta.get("fileid"))
        if entry.get("event") in ("deletefile", "deletefolder"):
            events.append({"type": "delete", "id": key})
        elif entry.get("event") in ("createfile", "modifyfile", "createfolder", "modifyfolder"):
            events.append({"type": "upsert", "id": key, "name": meta.get("name"), "folder": folder,
                           "parent": "d%s" % meta.get("parentfolderid")})
    return events, str(data.get("diffid", cursor))
