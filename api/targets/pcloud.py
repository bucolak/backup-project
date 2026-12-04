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