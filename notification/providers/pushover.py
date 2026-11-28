"""Bildirim türü: Pushover (telefona/bilgisayara anlık bildirim).

Ayarlar (Pushover oluşturulurken verilir):
    token: Pushover'da oluşturulan uygulamanın API token'ı (bildirimi gönderen uygulama)

Adres: kullanıcının Pushover kullanıcı anahtarı (user key). Kanal eklenirken Pushover'a sorulur:
anahtar geçerli ve en az bir aktif cihazı var mı.

Mesaj düz metin gider (Pushover'ın HTML desteği birkaç etiketle sınırlı; html kullanılmaz).
Sınırlar: başlık 250, mesaj 1024 karakter. Mesaj sığmazsa satırlar sondan atılır
(text önemli bilgi başta yazılır, bkz. provider.py); tek satır bile sığmazsa o satır kısaltılır.

Hata kodları:
    validate: invalid_address (anahtar geçersiz ya da aktif cihazı yok), settings_invalid (token geçersiz),
              address_unverifiable (Pushover'a o an ulaşılamadı)
    send:     settings_invalid, request_rejected, quota_exceeded (kalıcı: aynı istek tekrar edilse de olmaz)
              service_unavailable (geçici: Pushover'a ulaşılamadı ya da Pushover'da geçici sorun)
"""
from typing import Optional

import requests

from provider import Provider, Result

API_URL = "https://api.pushover.net/1"
TIMEOUT = 30          # bir istekte Pushover en fazla bu kadar saniye beklenir
TITLE_LIMIT = 250     # Pushover'ın başlık sınırı (karakter)
MESSAGE_LIMIT = 1024  # Pushover'ın mesaj sınırı (karakter)


def fit(text: str, limit: int) -> str:
    # Sınıra sığana kadar sondan satır atılır; tek satır kaldıysa ve hâlâ sığmıyorsa satır kısaltılır
    lines = text.rstrip().split("\n")
    while len(lines) > 1 and len("\n".join(lines)) > limit:
        lines.pop()
        while len(lines) > 1 and not lines[-1].strip():
            lines.pop()   # sonda boş satır kalmasın
    result = "\n".join(lines)
    return result if len(result) <= limit else result[:limit - 1] + "…"


class Pushover(Provider):

    def request(self, path: str, data: dict) -> Optional[dict]:
        # Pushover'a istek: cevap {"http": durum kodu, ...cevabın içeriği}. Ulaşılamazsa None.
        try:
            response = requests.post(API_URL + path, data=dict(data, token=self.settings["token"]), timeout=TIMEOUT)
        except requests.RequestException:
            return None
        try:
            content = response.json()
        except ValueError:
            content = {}
        return dict(content if isinstance(content, dict) else {}, http=response.status_code)

    def validate(self, address: str) -> Result:
        try:
            answer = self.request("/users/validate.json", {"user": address.strip()})
        except KeyError:
            return Result(False, "settings_invalid", permanent=True)
        if answer is None or answer["http"] >= 500:
            return Result(False, "address_unverifiable")
        if answer.get("status") == 1:
            return Result(True)
        if answer.get("token"):
            return Result(False, "settings_invalid", permanent=True)   # Pushover uygulama token'ını kabul etmedi
        return Result(False, "invalid_address", permanent=True)

    def send(self, address: str, title: str, text: str, html: Optional[str] = None) -> Result:
        try:
            answer = self.request("/messages.json", {"user": address.strip(), "title": fit(title, TITLE_LIMIT),
                                                     "message": fit(text, MESSAGE_LIMIT)})
        except KeyError:
            return Result(False, "settings_invalid", permanent=True)
        if answer is None or answer["http"] >= 500:
            return Result(False, "service_unavailable")
        if answer.get("status") == 1:
            return Result(True)
        if answer["http"] == 429:
            return Result(False, "quota_exceeded", permanent=True)   # aylık mesaj hakkı doldu
        if answer.get("token"):
            return Result(False, "settings_invalid", permanent=True)
        return Result(False, "request_rejected", permanent=True)

    def close(self) -> None:
        pass   # bağlantı tutulmaz: her mesaj ayrı bir istek


PROVIDER = Pushover