"""Kanallar: channels.json'u okuyup yazan fonksiyonlar.

Bir kanal: {"id": "...", "owner": "...", "type": "email", "address": "ali@firma.com", "name": "IT ekibi"}
owner: kanalı ekleyen tarafın verdiği sahip etiketi (bildirim sistemi anlamını bilmez, sadece süzer).
name: kanalın kullanıcıya görünen adı; isteğe bağlı ("" ise ad yok). Aynı sahipte iki kanal aynı adı alamaz.
"""
import json
import os
import uuid

from file_lock import locked

CHANNELS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "channels.json")


def read():
    try:
        with open(CHANNELS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def write(channels):
    with open(CHANNELS_PATH, "w", encoding="utf-8") as f:
        json.dump(channels, f, ensure_ascii=False, indent=2)


class NameTaken(Exception):
    """Aynı sahibin başka bir kanalı bu adı kullanıyor."""


def check_name(channels, owner, name, id=None):
    # Ad boş değilse aynı sahibin başka bir kanalında olmamalı (kontrol ve yazma aynı kilit içinde yapılır)
    if name and any(c["owner"] == owner and c.get("name") == name and c["id"] != id for c in channels):
        raise NameTaken()


def add_channel(owner, type, address, name=""):
    """Yeni kanal ekler, id'sini döndürür. Ad alınmışsa NameTaken."""
    channel = {"id": uuid.uuid4().hex, "owner": owner, "type": type, "address": address, "name": name}
    with locked(CHANNELS_PATH):
        channels = read()
        check_name(channels, owner, name)
        channels.append(channel)
        write(channels)
    return channel["id"]


def list_channels(owner):
    """Bir sahibin kanalları."""
    with locked(CHANNELS_PATH):
        return [c for c in read() if c["owner"] == owner]


def get_channel(id):
    """Tek bir kanal; yoksa None."""
    with locked(CHANNELS_PATH):
        return next((c for c in read() if c["id"] == id), None)


def update_channel(id, owner, type, address, name=None):
    """Kanalın türünü, adresini ve adını değiştirir (name None ise ad olduğu gibi kalır);
    sadece sahibi değiştirebilir. Değiştiyse True. Ad alınmışsa NameTaken."""
    with locked(CHANNELS_PATH):
        channels = read()
        for c in channels:
            if c["id"] == id and c["owner"] == owner:
                if name is not None:
                    check_name(channels, owner, name, id)
                    c["name"] = name
                c["type"], c["address"] = type, address
                write(channels)
                return True
        return False


def delete_channel(id, owner):
    """Kanalı siler; sadece sahibi silebilir. Silindiyse True."""
    with locked(CHANNELS_PATH):
        channels = read()
        kept = [c for c in channels if not (c["id"] == id and c["owner"] == owner)]
        if len(kept) == len(channels):
            return False
        write(kept)
        return True