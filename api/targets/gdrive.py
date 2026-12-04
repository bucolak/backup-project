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