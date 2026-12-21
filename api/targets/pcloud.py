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
