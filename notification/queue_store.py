"""Kuyruk: queue.json'u okuyup yazan fonksiyonlar.

Bir kayıt (her kanal için ayrı):
    id, reference, channel_id (ya da kanal olmadan gönderimde: type + address), title, text, html, callback_url,
    status ("pending" / "sent" / "failed"), attempts, next_attempt_at, error, created_at, sent_at,
    callback_status (None / "pending" / "done" / "failed"), callback_attempts, callback_next_at
"""
import json
import os
import uuid
from datetime import datetime

from file_lock import locked

QUEUE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "queue.json")


def now():
    return datetime.now().isoformat(timespec="seconds")


def read():
    try:
        with open(QUEUE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def write(messages):
    with open(QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(messages, f, ensure_ascii=False, indent=2)


def add_messages(targets, title, text, html, reference, callback_url):
    """Her hedef için bir kayıt ekler (pending). Kayıtların id'lerini döndürür.
    Hedef: {"channel_id": ...} ya da kanal olmadan {"type": ..., "address": ...}"""
    created = now()
    new = [{
        "id": uuid.uuid4().hex,
        "reference": reference,
        **target,
        "title": title,
        "text": text,
        "html": html,
        "callback_url": callback_url,
        "status": "pending",
        "attempts": 0,
        "next_attempt_at": created,
        "error": None,
        "created_at": created,
        "sent_at": None,
        "callback_status": None,
        "callback_attempts": 0,
        "callback_next_at": None
    } for target in targets]
    with locked(QUEUE_PATH):
        messages = read()
        messages.extend(new)
        write(messages)
    return [m["id"] for m in new]


def due_messages():
    """Durumu pending olan ve deneme zamanı gelmiş kayıtlar."""
    current = now()
    with locked(QUEUE_PATH):
        return [m for m in read() if m["status"] == "pending" and m["next_attempt_at"] <= current]


def due_callbacks():
    """Sonucu callback_url'e bildirilecek ve zamanı gelmiş kayıtlar."""
    current = now()
    with locked(QUEUE_PATH):
        return [m for m in read() if m["callback_status"] == "pending" and m["callback_next_at"] <= current]


def update_message(id, **fields):
    """Bir kaydın verilen alanlarını günceller (örn. status="sent", sent_at=...)."""
    with locked(QUEUE_PATH):
        messages = read()
        for m in messages:
            if m["id"] == id:
                m.update(fields)
        write(messages)