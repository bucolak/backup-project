"""Bildirim API'si: bildirim sisteminin dışarıya açılan kapısı.

İşçiden ayrı bir programdır. Sadece bu bilgisayardan erişilir (127.0.0.1:8002);
dışarıdan gelen istekler yedekleme API'si üzerinden (proxy) gelir.
Çalıştırma: python notify_api.py

Endpoint'ler:
    GET    /types                     açık bildirim türleri (settings.json'da enabled olanlar)
    GET    /channels?owner=...        bir sahibin kanalları
    POST   /channels                  kanal ekle (adres önce türün validate'i ile kontrol edilir)
    PUT    /channels/{id}?owner=...   kanalın türünü ve adresini değiştir (adres yine kontrol edilir)
    DELETE /channels/{id}?owner=...   kanalı sil
    POST   /messages                  bildirim gönder: her kanal için kuyruğa bir kayıt, cevap 202
                                      (channel_ids yerine "to": {type, address} ile kanal olmadan tek adrese)

Her istekte X-Api-Key header'ı olmalı ve settings.json'daki security.api_key ile aynı olmalı; değilse 401.

Hatalar cümle değil koddur: {"detail": "invalid_address"} gibi.
Adres o an doğrulanamadıysa (geçici hata) 503, geçersizse 400 döner.
"""
import hmac
from contextlib import asynccontextmanager
from typing import List, Optional

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

import channel_store
import queue_store
from registry import Registry, security_settings

HOST = "127.0.0.1"   # sadece bu bilgisayardan erişilir
PORT = 8002

registry = Registry()


@asynccontextmanager
async def lifespan(app):
    registry.start()   # türleri yükler, settings.json'u 30 sn'de bir kontrol eder
    yield


def check_api_key(x_api_key: str = Header(None)):
    """İsteği atan, anahtarı bilen program mı (yedekleme API'si)? Anahtar ayarlanmamışsa hiçbir istek kabul edilmez."""
    api_key = security_settings().get("api_key")
    # compare_digest: karşılaştırma süresi, anahtarın kaç harfinin tuttuğunu ele vermesin diye
    if not api_key or not x_api_key or not hmac.compare_digest(x_api_key, api_key):
        raise HTTPException(401, "invalid_api_key")


app = FastAPI(lifespan=lifespan, dependencies=[Depends(check_api_key)])   # bütün endpoint'lerde anahtar kontrolü


# İsteklerin gövdeleri: alanı eksik ya da yanlış türde olan istek FastAPI tarafından 422 ile reddedilir
class ChannelIn(BaseModel):
    owner: str
    type: str
    address: str
    name: str = ""                 # isteğe bağlı: kanalın görünen adı


class ChannelUpdate(BaseModel):
    type: str
    address: str
    name: Optional[str] = None     # gönderilmezse ad olduğu gibi kalır


class Target(BaseModel):
    type: str
    address: str


class MessageIn(BaseModel):
    # Bildirim ya sahibin kayıtlı kanallarına (channel_ids) ya da kanal olmadan doğrudan bir adrese (to) gider.
    # "to" tek seferlik gönderimler için: örneğin e-posta doğrulama kodu (adres kanal olarak kaydedilmez).
    owner: str
    channel_ids: List[str] = []
    to: Optional[Target] = None
    title: str
    text: str
    html: Optional[str] = None
    reference: Optional[str] = None
    callback_url: Optional[str] = None


def check_address(type, address):
    """Türün açık olduğunu ve adresin geçerli olduğunu kontrol eder; değilse hata fırlatır."""
    provider = registry.get(type)
    if provider is None:
        raise HTTPException(400, "invalid_type")   # tür yok ya da kapalı
    result = provider.validate(address)
    if not result.ok:
        # Kalıcı hata (adres geçersiz) 400; geçici hata (o an doğrulanamadı) 503
        raise HTTPException(400 if result.permanent else 503, result.error)


@app.get("/types")
def get_types():
    return sorted(registry.providers)


@app.get("/channels")
def get_channels(owner: str):
    return channel_store.list_channels(owner)


@app.post("/channels", status_code=201)
def add_channel(channel: ChannelIn):
    check_address(channel.type, channel.address)
    try:
        return {"id": channel_store.add_channel(channel.owner, channel.type, channel.address, channel.name.strip())}
    except channel_store.NameTaken:
        raise HTTPException(409, "channel_name_taken")


@app.put("/channels/{id}")
def update_channel(id: str, owner: str, channel: ChannelUpdate):
    if channel_store.get_channel(id) is None:
        raise HTTPException(404, "channel_not_found")
    check_address(channel.type, channel.address)
    name = channel.name.strip() if channel.name is not None else None
    try:
        updated = channel_store.update_channel(id, owner, channel.type, channel.address, name)
    except channel_store.NameTaken:
        raise HTTPException(409, "channel_name_taken")
    if not updated:
        raise HTTPException(404, "channel_not_found")   # kanal başka bir sahibin
    return {"id": id}


@app.delete("/channels/{id}")
def delete_channel(id: str, owner: str):
    if not channel_store.delete_channel(id, owner):
        raise HTTPException(404, "channel_not_found")
    return {"id": id}


@app.post("/messages", status_code=202)
def add_message(message: MessageIn):
    if message.to is not None:
        if message.channel_ids:
            raise HTTPException(400, "invalid_target")   # ikisi birden olmaz
        check_address(message.to.type, message.to.address)
        targets = [{"type": message.to.type, "address": message.to.address}]
    else:
        # Sahiplik kontrolü: bütün kanallar bu sahibin olmalı
        own = {c["id"] for c in channel_store.list_channels(message.owner)}
        if not message.channel_ids or not set(message.channel_ids) <= own:
            raise HTTPException(400, "invalid_channel")
        targets = [{"channel_id": channel_id} for channel_id in message.channel_ids]
    ids = queue_store.add_messages(targets, message.title, message.text, message.html,
                                   message.reference, message.callback_url)
    return {"ids": ids}


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)