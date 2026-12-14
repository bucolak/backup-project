"""İşçi: kuyruktaki bildirimleri gönderir ve sonuçlarını callback_url'e bildirir.

Bildirim API'sinden ayrı bir programdır. Çalıştırma: python worker.py

5 saniyede bir:
  1. Zamanı gelmiş pending kayıtları eskiden yeniye (FIFO) alır.
     Kanalı channels.json'dan bulur (kanal olmadan gönderimde tür ve adres kaydın kendisinde),
     türünün nesnesini registry'den alır ve send'i çağırır.
       başarılı                          -> sent
       geçici hata, tekrar hakkı var     -> 30 sn / 1 dk / 5 dk sonra tekrar
       kalıcı hata ya da tekrarlar bitti -> failed
       kanal yok ya da türü kapalı       -> failed
     Kullandığı türlerin bağlantılarını close() ile kapatır.
  2. Sonucu belli olan (sent / failed) kayıtları callback_url'e bildirir: id, reference, status, error.
     İstek HMAC-SHA256 ile imzalanır (anahtar: settings.json'daki security.callback_secret);
     imza X-Signature header'ında gider, karşı taraf aynı hesabı yapıp karşılaştırır.
     Callback başarısız olursa o da aynı aralıklarla tekrar denenir.
"""
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta

import requests

import channel_store
import queue_store
from registry import Registry, security_settings

POLL_SECONDS = 5                 # kuyruğa kaç saniyede bir bakılır
RETRY_DELAYS = [30, 60, 300]     # ilk denemeden sonraki 3 tekrarın bekleme süreleri (saniye)
CALLBACK_TIMEOUT = 30            # callback isteğinde en fazla kaç saniye beklenir

log = logging.getLogger("notification")


def later(seconds):
    return (datetime.now() + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def finish(message, status, error=None):
    """Kaydın son sonucunu yazar; callback_url varsa sonucun bildirilmesini sıraya koyar."""
    fields = {"status": status, "error": error}
    if status == "sent":
        fields["sent_at"] = queue_store.now()
    if message["callback_url"]:
        fields.update(callback_status="pending", callback_attempts=0, callback_next_at=queue_store.now())
    queue_store.update_message(message["id"], **fields)


def process_messages(registry):
    """Zamanı gelmiş bildirimleri gönderir."""
    messages = sorted(queue_store.due_messages(), key=lambda m: m["created_at"])   # FIFO
    used = set()   # bu turda kullanılan türlerin nesneleri (sonunda bağlantıları kapatılır)
    for message in messages:
        if message.get("address"):
            channel = {"type": message["type"], "address": message["address"]}   # kanal olmadan gönderim
        else:
            channel = channel_store.get_channel(message.get("channel_id"))
        if channel is None:
            finish(message, "failed", "channel_not_found")
            continue
        provider = registry.get(channel["type"])
        if provider is None:
            finish(message, "failed", "provider_unavailable")   # tür kapalı ya da yüklenemedi
            continue
        used.add(provider)
        result = provider.send(channel["address"], message["title"], message["text"], message["html"])
        attempts = message["attempts"] + 1
        if result.ok:
            queue_store.update_message(message["id"], attempts=attempts)
            finish(message, "sent")
        elif not result.permanent and attempts <= len(RETRY_DELAYS):
            queue_store.update_message(message["id"], attempts=attempts, error=result.error,
                                       next_attempt_at=later(RETRY_DELAYS[attempts - 1]))
        else:
            queue_store.update_message(message["id"], attempts=attempts)
            finish(message, "failed", result.error)
    for provider in used:
        provider.close()


def process_callbacks():
    """Sonucu belli olan kayıtları callback_url'e bildirir."""
    for message in queue_store.due_callbacks():
        payload = {"id": message["id"], "reference": message["reference"],
                   "status": message["status"], "error": message["error"]}
        security = security_settings()
        secret = security.get("callback_secret")
        ok = False
        if not secret:
            log.error("callback_secret is not set, could not sign the result: %s", message["id"])
        else:
            body = json.dumps(payload).encode("utf-8")   # imza tam olarak gönderilen bu baytlardan hesaplanır
            signature = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
            try:
                ok = requests.post(message["callback_url"], data=body, timeout=CALLBACK_TIMEOUT,
                                   headers={"Content-Type": "application/json", "X-Signature": signature}).ok
            except requests.RequestException:
                ok = False
        attempts = message["callback_attempts"] + 1
        if ok:
            queue_store.update_message(message["id"], callback_status="done", callback_attempts=attempts)
        elif attempts <= len(RETRY_DELAYS):
            queue_store.update_message(message["id"], callback_attempts=attempts,
                                       callback_next_at=later(RETRY_DELAYS[attempts - 1]))
        else:
            queue_store.update_message(message["id"], callback_status="failed", callback_attempts=attempts)
            log.error("Could not report the result (%s): %s", message["id"], message["callback_url"])


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    registry = Registry()
    registry.start()   # türleri yükler, settings.json'u 30 sn'de bir kontrol eder
    log.info("Worker started")
    while True:
        try:
            process_messages(registry)
            process_callbacks()
        except Exception:
            log.exception("İşçi turu başarısız")   # hata işçiyi durdurmasın, bir sonraki turda devam
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()