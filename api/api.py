import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional

import requests
from fastapi import Body, Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

LOG_RETENTION_DAYS = 30   # API'de kaç günlük log tutulacak
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backup.db")
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")   # panel: index.html, style.css, app.js, fonts/
RESTORE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "restore_tmp")   # servisten gelen dosyalar, indirilene kadar
PASSWORD_ITERATIONS = 600_000   # şifre hash'i kaç tur hesaplanır: tahmin denemelerini yavaşlatır (create_account.py de kullanır)
PASSWORD_MIN_LENGTH = 8         # yeni şifre en az kaç karakter olmalı (create_account.py de kullanır)
LANG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang")   # dil dosyaları: tr.json ...; hangisi kullanılacak: language.json


def load_language():
    # lang/language.json'daki dilin yazılarını okur: {"language": "tr"} -> lang/tr.json (API açılırken bir kez)
    with open(os.path.join(LANG_DIR, "language.json"), encoding="utf-8") as f:
        language = json.load(f)["language"]
    with open(os.path.join(LANG_DIR, language + ".json"), encoding="utf-8") as f:
        return language, json.load(f)


LANGUAGE, TEXTS = load_language()


def text(code, params=None):
    # Kod + değerlerden cümle (panelin t() fonksiyonunun aynısı): "{ad}" yerlerine değerler konur.
    # Değer de bir kod + değer ise ({"code", "params"}) önce o yazıya çevrilir.
    sentence = TEXTS.get(code, code)
    for name, value in (params or {}).items():
        if isinstance(value, dict) and "code" in value:
            value = error_text(value)
        sentence = sentence.replace("{%s}" % name, str(value))
    return sentence


def error_text(error):
    # Servisten gelen hata ({"code", "params"}) -> cümle. İşletim sistemi hatası: dil dosyasında
    # errno'sunun karşılığı varsa o, yoksa hatanın kendi yazısı. Eski biçim (düz yazı) olduğu gibi.
    if not isinstance(error, dict):
        return error
    params = error.get("params") or {}
    if error.get("code") == "error.os":
        reason = TEXTS.get("errno.%s" % params.get("errno"))
        if reason is None:
            return params.get("text", "")
        return text("error.os_path", {"reason": reason, "path": params["path"]}) if params.get("path") else reason
    return text(error.get("code", ""), params)

# Hedef türlerinin yazı olmayan bilgileri (local_path: hedef bu bilgisayardaki bir klasör mü); panel okur.
# Türlerin yazıları (ad, alan yazısı, örnek yol, hataları) dil dosyasında: target.<tür>.label ... (API açılırken bir kez)
TARGETS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "targets.json")
with open(TARGETS_PATH, encoding="utf-8") as f:
    TARGET_TYPES = json.load(f)

@asynccontextmanager
async def lifespan(app):
    # API başlayınca: ulaşılamayan makineleri dakikada bir kontrol eden arka plan görevi
    threading.Thread(target=offline_loop, daemon=True).start()
    yield


# CORS yok: panel API'nin kendi adresinden açılıyor, başka sitelerin sayfaları API'nin cevaplarını okuyamaz
# /docs, /redoc ve /openapi.json kapalı: API'nin bütün adreslerini dışarıya listelemesin
app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/")
def web():
    # Tarayıcıda API'nin adresi açılınca arayüzü gönder
    return FileResponse(os.path.join(WEB_DIR, "index.html"))


@app.get("/lang")
def get_language():
    # Panelin yazıları: seçili dilin dosyası. Giriş ekranının yazıları da buradan geldiği için giriş istemez.
    return {"language": LANGUAGE, "texts": TEXTS}


# Panelin stil, kod ve yazı tipi dosyaları: /assets/style.css, /assets/app.js, /assets/fonts/...
app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")


# ---------------- Giriş (login) ----------------
# Giriş yapılınca rastgele bir oturum anahtarı üretilir ve tarayıcıya çerez olarak verilir.
# Oturumlar hafızada tutulur: API yeniden başlarsa tekrar giriş yapmak gerekir.
SESSIONS = {}   # oturum anahtarı -> giriş yapan hesabın id'si


def require_login(session: Optional[str] = Cookie(None)):
    # Panelin kullandığı adresler: geçerli oturum çerezi yoksa 401. Varsa hesabın id'si döner.
    if session not in SESSIONS:
        raise HTTPException(401, "login_required")
    return SESSIONS[session]


def check_password(username, password):
    # accounts tablosundaki hash ile karşılaştır (şifrenin kendisi hiçbir yerde saklanmaz).
    # Doğruysa hesabın id'si, değilse None döner.
    connection = connect()
    row = connection.execute(
        "SELECT id, salt, iterations, hash FROM accounts WHERE username = ?", (username,)
    ).fetchone()
    connection.close()
    if row is None:
        # Kullanıcı adı yoksa da aynı hesaplama yapılır: cevap süresinden kullanıcı adının var olup olmadığı anlaşılmasın
        hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes(16), PASSWORD_ITERATIONS)
        return None
    account_id, salt, iterations, stored_hash = row
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations).hex()
    return account_id if hmac.compare_digest(digest, stored_hash) else None


# Giriş deneme sınırı: aynı IP'den aynı kullanıcı adına 10 dakikada 5 yanlış deneme -> o IP o hesap için 10 dakika bekler
LOGIN_MAX_FAILS = 5
LOGIN_FAIL_WINDOW = timedelta(minutes=10)
LOGIN_BLOCK = timedelta(minutes=10)
LOGIN_FAILS = {}     # (IP, kullanıcı adı) -> yanlış denemelerin zamanları (hafızada)
LOGIN_BLOCKED = {}   # (IP, kullanıcı adı) -> engelin biteceği zaman (hafızada)
# Şifre değiştirmede mevcut şifre için de aynı sınır, hesaba göre sayılır
PASSWORD_FAILS = {}    # hesap id'si -> yanlış mevcut şifre denemelerinin zamanları (hafızada)
PASSWORD_BLOCKED = {}  # hesap id'si -> engelin biteceği zaman (hafızada)


@app.post("/login")
def login(request: Request, response: Response, body: dict = Body()):
    connection = connect()
    has_account = connection.execute("SELECT 1 FROM accounts LIMIT 1").fetchone() is not None
    connection.close()
    if not has_account:
        raise HTTPException(503, "no_account")
    username = body.get("username", "")
    key = (request.client.host if request.client else "", username)
    now = datetime.now()
    if LOGIN_BLOCKED.get(key, now) > now:
        raise HTTPException(429, "too_many_attempts")
    account_id = check_password(username, body.get("password", ""))
    if account_id is None:
        fails = [t for t in LOGIN_FAILS.get(key, []) if now - t < LOGIN_FAIL_WINDOW] + [now]
        if len(fails) >= LOGIN_MAX_FAILS:
            LOGIN_BLOCKED[key] = now + LOGIN_BLOCK
            fails = []
        LOGIN_FAILS[key] = fails
        raise HTTPException(401, "wrong_credentials")
    LOGIN_FAILS.pop(key, None)   # doğru giriş: o IP'nin o hesap için yanlış deneme sayacı sıfırlanır
    token = secrets.token_urlsafe(32)
    SESSIONS[token] = account_id
    # httponly: sayfadaki JavaScript çerezi okuyamaz; secure: sadece HTTPS'te gönderilir;
    # samesite=strict: başka bir siteden gelen isteklere çerez eklenmez
    response.set_cookie("session", token, httponly=True, secure=True, samesite="strict")
    return {"ok": True}


@app.post("/logout")
def logout(response: Response, session: Optional[str] = Cookie(None)):
    SESSIONS.pop(session, None)
    response.delete_cookie("session", httponly=True, secure=True, samesite="strict")
    return {"ok": True}


@app.get("/me")
def me(session: Optional[str] = Cookie(None)):
    # Panel açılınca: giriş yapılmış mı?
    return {"logged_in": session in SESSIONS}


# jobs tablosunda olması gereken sütunlar. Yeni sütun eklenince buraya da yazılır;
# eski veritabanında yoksa connect() onu kendisi ekler (migration).
JOB_COLUMNS = {
    "machine_id": "TEXT",
    "source": "TEXT",
    "target_type": "TEXT",
    "target": "TEXT",
    "schedule": "TEXT",
    "mode": "TEXT DEFAULT 'copy'",
    "compression": "TEXT DEFAULT 'none'",
    "backup_type": "TEXT DEFAULT 'full'"
}


def connect():
    connection = sqlite3.connect(DB_PATH)
    connection.execute("PRAGMA foreign_keys = ON")   # SQLite'ta yabancı anahtar kuralları (ON DELETE CASCADE) varsayılan olarak kapalı
    connection.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            machine_id TEXT,
            source TEXT,
            target_type TEXT,
            target TEXT,
            schedule TEXT,
            mode TEXT DEFAULT 'copy',
            compression TEXT DEFAULT 'none',
            backup_type TEXT DEFAULT 'full'
        )
    """)

    # İşlerin bildirim kanalları (bir işin birden çok kanalı, bir kanalın birden çok işi olabilir).
    # channel_id: bildirim sistemindeki kanalın kimliği. İş silinince kanal bağları da silinir (CASCADE).
    connection.execute("""
        CREATE TABLE IF NOT EXISTS job_channels (
            job_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
            channel_id TEXT,
            PRIMARY KEY (job_id, channel_id)
        )
    """)

    # Her makinenin son gönderdiği durum (sonuçlar ve ilerleme); makine başına tek satır
    connection.execute("""
        CREATE TABLE IF NOT EXISTS machine_status (
            machine_id TEXT PRIMARY KEY,
            updated_at TEXT,
            status TEXT
        )
    """)

    # Servislerin gönderdiği log satırları. code + params: cümle değil kod ve değerler
    # (panel cümleyi dil dosyasından kurar: log.copied + {"path": ...}); message: kodu olmayan eski biçim satırlar
    connection.execute("""
        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            machine_id TEXT,
            account_id INTEGER,
            time TEXT,
            level TEXT,
            message TEXT,
            error TEXT,
            code TEXT,
            params TEXT
        )
    """)

    # Panel hesapları: şifrenin kendisi saklanmaz, rastgele salt ile PBKDF2 hash'i saklanır (create_account.py ekler)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            salt TEXT NOT NULL,
            iterations INTEGER NOT NULL,
            hash TEXT NOT NULL,
            created_at TEXT
        )
    """)

    # İşi yollarıyla ("kaynak -> hedef") tutan eski tablolar: iş düzenlenince kayıtları kayboluyordu.
    # Artık iş numarasıyla (job_id) tutuluyor; eski tablolar silinip yeniden oluşturulur (kayıtları silinir).
    for table in ("problems", "runs", "job_health"):
        if "job" in [row[1] for row in connection.execute("PRAGMA table_info(%s)" % table)]:
            connection.execute("DROP TABLE %s" % table)

    # Açık sorunlar: her sorun bir kere açılır (bir mail), düzelince silinir (bir mail).
    # job_id: sorunun ait olduğu iş (makinenin kendisiyle ilgili sorunda 0)
    # service_time: sorunun açıldığı an, servisin saatiyle (servisin durumdaki "updated" zamanı).
    # "Başlayamadı" sorunu, iş bu andan sonra gerçekten başlayınca kapanır (başlama zamanı da servisin saatiyle).
    connection.execute("""
        CREATE TABLE IF NOT EXISTS problems (
            machine_id TEXT,
            kind TEXT,
            job_id INTEGER,
            opened_at TEXT,
            params TEXT,
            service_time TEXT,
            PRIMARY KEY (machine_id, kind, job_id)
        )
    """)

    # Biten her çalışma (Genel bakış: zaman çizelgesi ve son 14 gün). 30 günden eskiler silinir.
    # İş silinince çalışmaları da silinir (CASCADE).
    connection.execute("""
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            machine_id TEXT,
            job_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
            started TEXT,
            finished TEXT,
            files INTEGER,
            failed INTEGER,
            UNIQUE (job_id, finished)
        )
    """)

    # Genel bakıştaki olay akışı: yedekleme başladı/bitti, sorun açıldı/düzeldi, makine eklendi/çıkarıldı,
    # geri yükleme indirildi. 30 günden eskiler silinir.
    # Cümle saklanmaz: olayın türü (kind), işi (job) ve değerleri (params); panel cümleyi dil dosyasından kurar.
    # job: o anki "kaynak -> hedef" yazısı (iş sonradan değişse de olay o anki hâlini gösterir)
    # Eski biçimdeki (cümleli) tablo silinip yeniden oluşturulur: eski olaylar silinir.
    if "text" in [row[1] for row in connection.execute("PRAGMA table_info(events)")]:
        connection.execute("DROP TABLE events")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER,
            machine_id TEXT,
            time TEXT,
            kind TEXT,
            job TEXT,
            params TEXT
        )
    """)

    # İşlerin en son ne zaman başarılı olduğu ("uzun süredir başarılı olmadı" bildirimi için).
    # İş silinince kaydı da silinir (CASCADE).
    connection.execute("""
        CREATE TABLE IF NOT EXISTS job_health (
            job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
            machine_id TEXT,
            first_seen TEXT,
            last_success TEXT,
            last_finished TEXT,
            last_started TEXT
        )
    """)

    # Makineler: her servis ilk açılışta kaydolur, bir kimlik (id) ve gizli anahtar alır.
    # Gizli anahtarın kendisi saklanmaz, sadece SHA-256 hash'i saklanır.
    # account_id: makinenin bağlı olduğu hesap (eşleştirme kodu panele girilene kadar boş).
    # Aynı hesapta iki makine aynı adı alamaz; farklı hesaplar aynı adı kullanabilir.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS machines (
            id TEXT PRIMARY KEY,
            secret_hash TEXT NOT NULL,
            name TEXT,
            created_at TEXT,
            account_id INTEGER,
            pair_code TEXT UNIQUE,
            pair_expires TEXT,
            UNIQUE (account_id, name)
        )
    """)

    # Geri yükleme istekleri: "list" (işin hedefindeki dosyaları listele) ya da "file" (bir dosyayı getir)
    # status: pending (servis bekleniyor) -> ready (hazır) / error; indirilen dosya: downloaded
    connection.execute("""
        CREATE TABLE IF NOT EXISTS restore_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            machine_id TEXT,
            source TEXT,
            target TEXT,
            target_type TEXT,
            kind TEXT,
            path TEXT,
            status TEXT,
            files TEXT,
            error TEXT,
            created_at TEXT
        )
    """)

    # Migration: tablo eski yapıdaysa eksik sütunları ekle (veriler korunur)
    existing = [row[1] for row in connection.execute("PRAGMA table_info(jobs)")]
    for name, column_type in JOB_COLUMNS.items():
        if name not in existing:
            connection.execute("ALTER TABLE jobs ADD COLUMN %s %s" % (name, column_type))
    if "email" in [row[1] for row in connection.execute("PRAGMA table_info(accounts)")]:
        # Bildirim e-postası kalktı (bildirimler artık işlerin kanallarına gidiyor): sütun silinir
        connection.execute("ALTER TABLE accounts DROP COLUMN email")
    problem_columns = [row[1] for row in connection.execute("PRAGMA table_info(problems)")]
    if "last_run" in problem_columns:
        # Önceki deneme (işin son başlama zamanı): düzenlenen işin yeni yolu daha önce çalıştıysa yanlış kapanıyordu
        connection.execute("ALTER TABLE problems DROP COLUMN last_run")
    if "service_time" not in problem_columns:
        connection.execute("ALTER TABLE problems ADD COLUMN service_time TEXT")
    if "code" not in [row[1] for row in connection.execute("PRAGMA table_info(logs)")]:
        # Loglar kod + değer biçimine geçti: eski (cümleli) loglar silinir
        connection.execute("ALTER TABLE logs ADD COLUMN code TEXT")
        connection.execute("ALTER TABLE logs ADD COLUMN params TEXT")
        connection.execute("DELETE FROM logs")
    connection.commit()

    return connection


# ---------------- Makineler ----------------
@app.post("/machines/register")
def register_machine(body: dict = Body()):
    # Servis ilk açılışta buraya gelir: makineye yeni bir id ve gizli anahtar verilir.
    # Gizli anahtar sadece bu cevapta bir kere gönderilir; servis onu machine.json'a yazar.
    name = body.get("name")
    if not isinstance(name, str):
        raise HTTPException(400, "name_not_text")
    machine_id = str(uuid.uuid4())
    secret = secrets.token_urlsafe(32)
    secret_hash = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    connection = connect()
    with connection:
        connection.execute(
            "INSERT INTO machines (id, secret_hash, name, created_at) VALUES (?, ?, ?, ?)",
            (machine_id, secret_hash, name.strip(), datetime.now().isoformat(timespec="seconds"))
        )
    connection.close()
    return {"id": machine_id, "secret": secret}


def require_machine(x_machine_id: Optional[str] = Header(None), x_machine_secret: Optional[str] = Header(None)):
    # Servisin kullandığı adresler: makine id'si ve gizli anahtarı başlıklarda gelir.
    # Gizli anahtarın hash'i DB'dekiyle aynı değilse 401. Doğruysa makinenin id'si döner.
    if not x_machine_id or not x_machine_secret:
        raise HTTPException(401, "machine_credentials_required")
    connection = connect()
    row = connection.execute("SELECT secret_hash FROM machines WHERE id = ?", (x_machine_id,)).fetchone()
    connection.close()
    digest = hashlib.sha256(x_machine_secret.encode("utf-8")).hexdigest()
    if row is None or not hmac.compare_digest(digest, row[0]):
        raise HTTPException(401, "wrong_machine_credentials")
    return x_machine_id


# Eşleştirme kodu: 8 karakter, karışan karakterler (0/O, 1/I) yok; ekranda XXXX-XXXX gösterilir
PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PAIR_LIFETIME = timedelta(hours=24)          # kod 24 saat içinde girilmezse geçersiz olur
PAIR_MAX_FAILS = 5                           # bir hesap 10 dakikada 5 kez yanlış kod girerse
PAIR_FAIL_WINDOW = timedelta(minutes=10)
PAIR_BLOCK = timedelta(minutes=10)           # 10 dakika boyunca kod giremez
PAIR_FAILS = {}                              # hesap id'si -> yanlış denemelerin zamanları (hafızada)
PAIR_BLOCKED = {}                            # hesap id'si -> engelin biteceği zaman (hafızada)


def now_utc():
    return datetime.now(timezone.utc)


def add_event_log(connection, machine_id, account_id, code, params):
    # Panelde yapılan makine işlemleri (eklendi / çıkarıldı) o makinenin loglarına yazılır (kod + değerler)
    connection.execute(
        "INSERT INTO logs (machine_id, account_id, time, level, code, params) VALUES (?, ?, ?, ?, ?, ?)",
        (machine_id, account_id, datetime.now().isoformat(timespec="milliseconds"), "INFO", code, json.dumps(params))
    )


@app.get("/machines/me")
def machine_me(machine_id: str = Depends(require_machine)):
    # Servis: bir hesaba bağlı mıyım? Bağlı değilse geçerli eşleştirme kodu (süresi dolmuşsa yenisi üretilir)
    connection = connect()
    account_id, code, expires = connection.execute(
        "SELECT account_id, pair_code, pair_expires FROM machines WHERE id = ?", (machine_id,)
    ).fetchone()
    if account_id is not None:
        connection.close()
        return {"paired": True}
    if code is None or datetime.fromisoformat(expires) <= now_utc():
        expires = (now_utc() + PAIR_LIFETIME).isoformat(timespec="seconds")
        while True:
            code = "".join(secrets.choice(PAIR_ALPHABET) for _ in range(8))
            try:
                with connection:
                    connection.execute("UPDATE machines SET pair_code = ?, pair_expires = ? WHERE id = ?",
                                       (code, expires, machine_id))
                break
            except sqlite3.IntegrityError:
                continue   # aynı kod başka makinede varsa yenisini üret
    connection.close()
    return {"paired": False, "pair_code": code[:4] + "-" + code[4:], "pair_expires": expires}


@app.get("/machines")
def get_machines(account_id: int = Depends(require_login)):
    # Panel: bu hesabın makineleri (id, adı ve API'ye ilk kaydolduğu zaman)
    connection = connect()
    rows = connection.execute("SELECT id, name, created_at FROM machines WHERE account_id = ? ORDER BY name, id",
                              (account_id,)).fetchall()
    connection.close()
    return [{"id": id, "name": name, "created_at": created_at} for id, name, created_at in rows]


def machine_name_or_400(body):
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(400, "name_required")
    return name.strip()


@app.post("/machines/pair")
def pair_machine(body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"code", "name"} -> kodun ait olduğu makineyi bu hesaba bağla
    now = now_utc()
    if PAIR_BLOCKED.get(account_id, now) > now:
        raise HTTPException(429, "too_many_attempts")
    name = machine_name_or_400(body)
    code = str(body.get("code", "")).upper().replace("-", "").replace(" ", "")

    connection = connect()
    row = connection.execute(
        "SELECT id, pair_expires FROM machines WHERE pair_code = ? AND account_id IS NULL", (code,)
    ).fetchone()
    if row is None or datetime.fromisoformat(row[1]) <= now:
        connection.close()
        fails = [t for t in PAIR_FAILS.get(account_id, []) if now - t < PAIR_FAIL_WINDOW] + [now]
        if len(fails) >= PAIR_MAX_FAILS:
            PAIR_BLOCKED[account_id] = now + PAIR_BLOCK
            fails = []
        PAIR_FAILS[account_id] = fails
        raise HTTPException(400, "wrong_or_expired_code")

    machine_id = row[0]
    try:
        with connection:
            connection.execute(
                "UPDATE machines SET account_id = ?, name = ?, pair_code = NULL, pair_expires = NULL WHERE id = ?",
                (account_id, name, machine_id)
            )
            # Eşleşmeden önce gelen loglar da artık bu hesapta görünsün
            connection.execute("UPDATE logs SET account_id = ? WHERE machine_id = ? AND account_id IS NULL",
                               (account_id, machine_id))
            add_event_log(connection, machine_id, account_id, "log.machine_added", {"name": name})
            add_event(connection, account_id, machine_id, "machine_added")
    except sqlite3.IntegrityError:
        raise HTTPException(409, "duplicate_machine_name")
    finally:
        connection.close()
    return {"id": machine_id, "name": name}


def own_machine(connection, machine_id, account_id):
    # Makine bu hesabın değilse 404
    row = connection.execute("SELECT name FROM machines WHERE id = ? AND account_id = ?",
                             (machine_id, account_id)).fetchone()
    if row is None:
        connection.close()
        raise HTTPException(404, "machine_not_found")
    return row[0]


@app.put("/machines/{machine_id}/name")
def rename_machine(machine_id: str, body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: makinenin adını değiştir (aynı hesapta aynı ad olamaz)
    name = machine_name_or_400(body)
    connection = connect()
    own_machine(connection, machine_id, account_id)
    try:
        with connection:
            connection.execute("UPDATE machines SET name = ? WHERE id = ?", (name, machine_id))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "duplicate_machine_name")
    finally:
        connection.close()
    return {"id": machine_id, "name": name}


@app.delete("/machines/{machine_id}")
def remove_machine(machine_id: str, account_id: int = Depends(require_login)):
    # Panel: makineyi hesaptan çıkar. Makinenin işleri silinir; logları hesapta kalır.
    # Makine kaydı silinmez: servis yeni bir eşleştirme kodu alır, istenirse tekrar eklenebilir.
    connection = connect()
    name = own_machine(connection, machine_id, account_id)
    with connection:
        # Bildirim, makinenin işlerinin kanallarına gider: işler silinmeden önce
        notify(connection, account_id, machine_id, name, "removed")
        connection.execute("DELETE FROM jobs WHERE machine_id = ?", (machine_id,))
        connection.execute(
            "UPDATE machines SET account_id = NULL, pair_code = NULL, pair_expires = NULL WHERE id = ?",
            (machine_id,)
        )
        add_event_log(connection, machine_id, account_id, "log.machine_removed", {"name": name})
        add_event(connection, account_id, machine_id, "machine_removed")
        # Makinenin açık sorunları ve iş kayıtları sessizce silinir (hesapta değil artık)
        connection.execute("DELETE FROM problems WHERE machine_id = ?", (machine_id,))
        connection.execute("DELETE FROM job_health WHERE machine_id = ?", (machine_id,))
    connection.close()
    return {"removed": True}


@app.get("/targets")
def get_targets(account_id: int = Depends(require_login)):
    # Panel: iş formundaki hedef türü listesi
    return TARGET_TYPES


@app.get("/jobs")
def get_jobs(session: Optional[str] = Cookie(None), x_machine_id: Optional[str] = Header(None),
             x_machine_secret: Optional[str] = Header(None)):
    # Kimlik başlıklarıyla gelen servis: sadece kendi işleri. Başlıksız gelen panel: giriş gerekli, hesabın makinelerinin işleri.
    # id: işin kalıcı numarası (iş düzenlense de değişmez); servis durumu bu numarayla bildirir.
    if x_machine_id is not None:
        machine_id = require_machine(x_machine_id, x_machine_secret)
    else:
        account_id = require_login(session)
        machine_id = None
    connection = connect()
    if machine_id is None:
        rows = connection.execute(
            "SELECT id, machine_id, source, target_type, target, schedule, mode, compression, backup_type FROM jobs"
            " WHERE machine_id IN (SELECT id FROM machines WHERE account_id = ?) ORDER BY id",
            (account_id,)
        ).fetchall()
        # Panel: her işin bildirim kanalları da gider (servislere gitmez, onlar bildirimle ilgilenmez)
        channels = {}
        for job_id, channel_id in connection.execute(
                "SELECT job_id, channel_id FROM job_channels WHERE job_id IN"
                " (SELECT id FROM jobs WHERE machine_id IN (SELECT id FROM machines WHERE account_id = ?))",
                (account_id,)):
            channels.setdefault(job_id, []).append(channel_id)
        connection.close()
        return [{"id": job_id, "machine_id": machine_id, "source": source, "target_type": target_type,
                 "target": target, "schedule": json.loads(schedule), "mode": mode, "compression": compression,
                 "backup_type": backup_type, "channel_ids": channels.get(job_id, [])}
                for job_id, machine_id, source, target_type, target, schedule, mode, compression, backup_type in rows]
    rows = connection.execute(
        "SELECT id, machine_id, source, target_type, target, schedule, mode, compression, backup_type FROM jobs WHERE machine_id = ? ORDER BY id",
        (machine_id,)
    ).fetchall()
    connection.close()
    return [{"id": job_id, "machine_id": machine_id, "source": source, "target_type": target_type,
             "target": target, "schedule": json.loads(schedule), "mode": mode, "compression": compression,
             "backup_type": backup_type}
            for job_id, machine_id, source, target_type, target, schedule, mode, compression, backup_type in rows]


def check_job_body(connection, job, account_id):
    # Panelden gelen iş: makinesi bu hesabın olmalı, hedef türü yazılmış olmalı
    if connection.execute("SELECT 1 FROM machines WHERE id = ? AND account_id = ?",
                          (job.get("machine_id"), account_id)).fetchone() is None:
        raise HTTPException(400, "job_machine_not_in_account")
    if not job.get("target_type"):
        raise HTTPException(400, "job_target_type_missing")


def own_job(connection, job_id, account_id):
    # İş bu hesabın bir makinesine ait olmalı; işin makinesini döndürür
    row = connection.execute(
        "SELECT machine_id FROM jobs WHERE id = ? AND machine_id IN (SELECT id FROM machines WHERE account_id = ?)",
        (job_id, account_id)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "job_not_found")
    return row[0]


def write_job_channels(connection, job_id, job):
    # İşin kanalları: eskiler silinir, gönderilenler yazılır
    connection.execute("DELETE FROM job_channels WHERE job_id = ?", (job_id,))
    for channel_id in set(job.get("channel_ids") or []):
        connection.execute("INSERT INTO job_channels (job_id, channel_id) VALUES (?, ?)", (job_id, channel_id))


@app.post("/jobs", status_code=201)
def add_job(job: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: yeni iş -> {"id"}
    connection = connect()
    try:
        check_job_body(connection, job, account_id)
        with connection:
            cursor = connection.execute(
                "INSERT INTO jobs (machine_id, source, target_type, target, schedule, mode, compression, backup_type) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (job["machine_id"], job["source"], job["target_type"], job["target"],
                 json.dumps(job["schedule"]), job.get("mode", "copy"), job.get("compression", "none"),
                 job.get("backup_type", "full"))
            )
            write_job_channels(connection, cursor.lastrowid, job)
    finally:
        connection.close()
    return {"id": cursor.lastrowid}


@app.put("/jobs/{job_id}")
def update_job(job_id: int, job: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: işi düzenle. Numarası değişmez: açık sorunları, geçmişi ve kanalları işle birlikte kalır.
    connection = connect()
    try:
        old_machine = own_job(connection, job_id, account_id)
        check_job_body(connection, job, account_id)
        with connection:
            connection.execute(
                "UPDATE jobs SET machine_id = ?, source = ?, target_type = ?, target = ?, schedule = ?, mode = ?,"
                " compression = ?, backup_type = ? WHERE id = ?",
                (job["machine_id"], job["source"], job["target_type"], job["target"],
                 json.dumps(job["schedule"]), job.get("mode", "copy"), job.get("compression", "none"),
                 job.get("backup_type", "full"), job_id)
            )
            if job["machine_id"] != old_machine:
                # İş başka makineye taşındı: eski makinedeki sorunları, sağlık kaydı ve geçmişi silinir
                connection.execute("DELETE FROM problems WHERE job_id = ?", (job_id,))
                connection.execute("DELETE FROM job_health WHERE job_id = ?", (job_id,))
                connection.execute("DELETE FROM runs WHERE job_id = ?", (job_id,))
            write_job_channels(connection, job_id, job)
    finally:
        connection.close()
    return {"saved": True}


@app.delete("/jobs/{job_id}")
def delete_job(job_id: int, account_id: int = Depends(require_login)):
    # Panel: işi sil. Kanal bağları, sağlık kaydı ve geçmişi CASCADE ile silinir; açık sorunları burada.
    connection = connect()
    try:
        own_job(connection, job_id, account_id)
        with connection:
            connection.execute("DELETE FROM problems WHERE job_id = ?", (job_id,))
            connection.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    finally:
        connection.close()
    return {"deleted": True}


@app.post("/status")
def save_status(status: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis durumunu gönderir; makinenin eski durumunun yerine yazılır
    connection = connect()
    with connection:
        connection.execute(
            "INSERT OR REPLACE INTO machine_status (machine_id, updated_at, status) VALUES (?, ?, ?)",
            (machine_id, datetime.now().isoformat(timespec="seconds"), json.dumps(status))
        )
        check_status(connection, machine_id, status)   # sorun açıldı / düzeldi mi? (bildirim)
    connection.close()
    return {"saved": True}


@app.get("/status")
def get_status(account_id: int = Depends(require_login)):
    # Panel: bu hesabın makinelerinin son durumu
    connection = connect()
    rows = connection.execute(
        "SELECT machine_id, updated_at, status FROM machine_status"
        " WHERE machine_id IN (SELECT id FROM machines WHERE account_id = ?) ORDER BY machine_id",
        (account_id,)
    ).fetchall()
    connection.close()
    return [{"machine_id": machine_id, "updated_at": updated_at, "status": json.loads(status)}
            for machine_id, updated_at, status in rows]


@app.post("/logs")
def save_logs(entries: list = Body(), machine_id: str = Depends(require_machine)):
    # Servisin yeni log satırlarını kaydet, 30 günden eskileri sil
    cutoff = (datetime.now() - timedelta(days=LOG_RETENTION_DAYS)).isoformat(timespec="milliseconds")
    # Log, makinenin o an bağlı olduğu hesaba yazılır (bağlı değilse boş; eşleşince hesaba geçer)
    connection = connect()
    account_id = connection.execute("SELECT account_id FROM machines WHERE id = ?", (machine_id,)).fetchone()[0]
    with connection:
        connection.execute("DELETE FROM runs WHERE finished < ?", (cutoff,))
        connection.execute("DELETE FROM events WHERE time < ?", (cutoff,))
        for entry in entries:
            connection.execute(
                "INSERT INTO logs (machine_id, account_id, time, level, message, error, code, params) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (machine_id, account_id, entry.get("time"), entry.get("level"),
                 translate_os_error(entry.get("message")), entry.get("error"),
                 entry.get("code"), json.dumps(entry["params"]) if "params" in entry else None)
            )
        connection.execute("DELETE FROM logs WHERE time < ?", (cutoff,))
    connection.close()
    return {"saved": len(entries)}


@app.get("/logs")
def get_logs(machine_id: Optional[str] = None, level: Optional[str] = None, since: Optional[str] = None,
             q: Optional[str] = None, limit: int = 500, account_id: int = Depends(require_login)):
    # Panel: bu hesabın en yeni log satırları; makineye, seviyeye, başlangıç zamanına (since, "YYYY-AA-GG...")
    # ve aramaya (q: satırın değerlerinde ya da eski biçimdeki mesajında geçen yazı) göre filtrelenebilir.
    # Makinenin adı da gelir: hesaptan çıkarılmış makinenin eski logları da adıyla görünsün.
    query = ("SELECT logs.machine_id, machines.name, logs.time, logs.level, logs.message, logs.error, logs.code, logs.params"
             " FROM logs LEFT JOIN machines ON machines.id = logs.machine_id WHERE logs.account_id = ?")
    params = [account_id]
    if machine_id:
        query += " AND logs.machine_id = ?"
        params.append(machine_id)
    if level:
        query += " AND logs.level = ?"
        params.append(level)
    if since:
        query += " AND logs.time >= ?"
        params.append(since)
    if q:
        # Değerler (dosya yolları, makine adları...) params'ta JSON olarak duruyor; JSON'da \ iki kez yazılır
        query += " AND (logs.params LIKE ? OR logs.message LIKE ? OR logs.code LIKE ?)"
        like = "%" + q.replace("\\", "\\\\") + "%"
        params += [like, "%" + q + "%", "%" + q + "%"]
    query += " ORDER BY logs.time DESC, logs.id DESC LIMIT ?"
    params.append(limit)

    connection = connect()
    rows = connection.execute(query, params).fetchall()
    connection.close()
    return [{"machine_id": machine_id, "machine_name": name, "time": time, "level": level,
             "message": message, "error": error, "code": code, "params": json.loads(params) if params else {}}
            for machine_id, name, time, level, message, error, code, params in rows]


# ---------------- Geri yükleme ----------------
# Hedef türü ne olursa olsun aynı akış: istek tabloya yazılır, servis 5 saniyede bir sorar,
# listeyi/dosyayı hedeften alıp API'ye gönderir. API hedef türlerini bilmez, bulut token'ı tutmaz.

def create_restore(job_id, kind, account_id, path=None):
    # İsteği kaydeder; servis alıp yerine getirene kadar "pending" kalır.
    # İş bu hesabın bir makinesine ait olmalı; isteğe işin o anki makinesi, yolları ve hedef türü yazılır.
    connection = connect()
    row = connection.execute(
        "SELECT machine_id, source, target, target_type FROM jobs"
        " WHERE id = ? AND machine_id IN (SELECT id FROM machines WHERE account_id = ?)",
        (job_id, account_id)
    ).fetchone()
    if row is None:
        connection.close()
        raise HTTPException(404, "job_not_found")
    with connection:
        cursor = connection.execute(
            "INSERT INTO restore_requests (machine_id, source, target, target_type, kind, path, status, files, error, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row + (kind, path, "pending", None, None, datetime.now().isoformat(timespec="seconds"))
        )
    connection.close()
    return {"id": cursor.lastrowid}


def get_restore(request_id):
    connection = connect()
    row = connection.execute(
        "SELECT id, machine_id, target, target_type, kind, path, status, files, error FROM restore_requests WHERE id = ?",
        (request_id,)
    ).fetchone()
    connection.close()
    if row is None:
        raise HTTPException(404, "restore_request_not_found")
    keys = ("id", "machine_id", "target", "target_type", "kind", "path", "status", "files", "error")
    result = dict(zip(keys, row))
    result["files"] = json.loads(result["files"]) if result["files"] else None
    try:
        result["error"] = json.loads(result["error"]) if result["error"] else None
    except ValueError:
        pass   # eski biçim: düz yazı
    return result


def set_restore(request_id, status, files=None, error=None):
    connection = connect()
    with connection:
        connection.execute(
            "UPDATE restore_requests SET status = ?, files = ?, error = ? WHERE id = ?",
            (status, json.dumps(files) if files is not None else None, error, request_id)
        )
    connection.close()


# Panel
def account_restore(request_id, account_id):
    # Panel sadece kendi hesabının makinelerine ait isteği görebilir
    r = get_restore(request_id)
    connection = connect()
    row = connection.execute("SELECT 1 FROM machines WHERE id = ? AND account_id = ?",
                             (r["machine_id"], account_id)).fetchone()
    connection.close()
    if row is None:
        raise HTTPException(404, "restore_request_not_found")
    return r


@app.post("/restore/list")
def restore_list(job: dict = Body(), account_id: int = Depends(require_login)):
    # Body: {"job_id"} -> işin hedefindeki dosyaları listeleme isteği
    return create_restore(job.get("job_id"), "list", account_id)


@app.post("/restore/file")
def restore_file(job: dict = Body(), account_id: int = Depends(require_login)):
    # Body: {"job_id", "path"} -> tek bir dosyayı getirme isteği
    return create_restore(job.get("job_id"), "file", account_id, job.get("path"))


@app.get("/restore/requests/{request_id}")
def restore_status(request_id: int, account_id: int = Depends(require_login)):
    # Panel isteğin durumunu buradan takip eder
    return account_restore(request_id, account_id)


@app.get("/restore/download/{request_id}")
def restore_download(request_id: int, account_id: int = Depends(require_login)):
    r = account_restore(request_id, account_id)
    if r["kind"] != "file" or r["status"] != "ready":
        raise HTTPException(409, "file_not_ready")
    name = r["path"].split("/")[-1]

    # Servisin gönderdiği dosyayı ver, gönderim bitince sil
    path = os.path.join(RESTORE_DIR, str(request_id))
    set_restore(request_id, "downloaded")
    connection = connect()
    with connection:
        add_event(connection, account_id, r["machine_id"], "restore", params={"path": r["path"]})
    connection.close()
    return FileResponse(path, filename=name, background=BackgroundTask(os.remove, path))


# Servis
def own_request(request_id, machine_id):
    # Servis sadece kendi makinesine ait isteğe cevap verebilir
    if get_restore(request_id)["machine_id"] != machine_id:
        raise HTTPException(403, "restore_request_other_machine")


@app.get("/restore/pending")
def restore_pending(machine_id: str = Depends(require_machine)):
    # Servis: bu makinenin bekleyen istekleri
    connection = connect()
    rows = connection.execute(
        "SELECT id, kind, target, target_type, path FROM restore_requests WHERE machine_id = ? AND status = 'pending' ORDER BY id",
        (machine_id,)
    ).fetchall()
    connection.close()
    return [{"id": id, "kind": kind, "target": target, "target_type": target_type, "path": path}
            for id, kind, target, target_type, path in rows]


@app.post("/restore/requests/{request_id}/list")
def restore_list_done(request_id: int, files: list = Body(), machine_id: str = Depends(require_machine)):
    # Servis: istenen dosya listesini gönderdi
    own_request(request_id, machine_id)
    set_restore(request_id, "ready", files=files)
    return {"saved": len(files)}


@app.post("/restore/requests/{request_id}/file")
async def restore_file_done(request_id: int, request: Request, machine_id: str = Depends(require_machine)):
    # Servis: istenen dosyanın içeriğini gönderdi; indirilene kadar restore_tmp'de durur
    own_request(request_id, machine_id)
    os.makedirs(RESTORE_DIR, exist_ok=True)
    with open(os.path.join(RESTORE_DIR, str(request_id)), "wb") as f:
        async for chunk in request.stream():
            f.write(chunk)
    set_restore(request_id, "ready")
    return {"saved": True}


@app.post("/restore/requests/{request_id}/error")
def restore_error(request_id: int, body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis: isteği yerine getiremedi
    own_request(request_id, machine_id)
    set_restore(request_id, "error", error=json.dumps(body.get("error"), ensure_ascii=False))   # kod + değerler
    return {"saved": True}


# ---------------- Bildirimler ----------------
# Bildirimleri ayrı bildirim sistemi (notification/) gönderir: API ona mesajı ve hangi kanallara gideceğini söyler,
# sonucu bildirim sistemi callback ile geri bildirir. Bağlantı bilgileri api klasöründeki notification.json'da
# (url, api_key, callback_secret, callback_url, panel_url); dosya yoksa bildirim gönderilmez.
# Her sorun bir kere açılır (problems tablosu): açılınca bir bildirim, düzelince bir bildirim.
# Mesajın yazıları dil dosyasından: mail.* (başlıklar: problem.<tür>.title / .resolved, event.machine_removed)
NOTIFICATION_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "notification.json")
NOTIFICATION_TIMEOUT = 10                # bildirim API'sinin cevabı en fazla kaç saniye beklenir
OFFLINE_AFTER = timedelta(minutes=10)    # işin zamanından bu kadar sonra hâlâ haber yoksa "ulaşılamıyor"
OFFLINE_CHECK_SECONDS = 60               # zamanı geçen işler kaç saniyede bir kontrol edilir
DAYS = ["pzt", "sal", "car", "per", "cum", "cmt", "paz"]   # servisteki gün adlarıyla aynı
NO_SUCCESS_DAYS = 3                      # bir iş bu kadar gündür hiç başarılı olmadıysa (seyrek işlerde aralığın 2 katı)
log = logging.getLogger("uvicorn.error")         # API'nin kendi log'u (api-service.err.log)

# Mesajın rengi: sorun gri, olumlu (düzeldi, makine çıkarıldı) mavi
MAIL_GRAY = "#4b5563"
MAIL_BLUE = "#1d5fa8"
ERRNO_PATTERN = re.compile(r"\[Errno (\d+)\] [^:]*(: .*)?$")


def translate_os_error(text):
    # Eski biçim (kodsuz) log satırlarındaki işletim sistemi hataları: [Errno numara] -> dil dosyasındaki karşılığı (errno.N)
    if not text:
        return text
    match = ERRNO_PATTERN.search(text)
    if match and "errno.%s" % match.group(1) in TEXTS:
        text = text[:match.start()] + TEXTS["errno.%s" % match.group(1)] + (match.group(2) or "")
    return text


def turkish_error(text):
    # Mesajdaki "Sebep" satırı: işletim sistemi hataları çevrilir, ilk harf büyütülür
    if not text:
        return text
    text = translate_os_error(text)
    first = "İ" if text[0] == "i" else text[0].upper()
    return first + text[1:]


def format_duration(seconds):
    # 13860 -> "3 saat 51 dakika"
    minutes = int(seconds // 60)
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    parts = [text("duration.day", {"n": days}) if days else "", text("duration.hour", {"n": hours}) if hours else "",
             text("duration.minute", {"n": minutes}) if minutes and not days else ""]
    return " ".join(p for p in parts if p) or text("duration.less_than_minute")


def mail_title_code(kind):
    # Mesaj türünün başlığının kodu: panelin sorun ve olay başlıklarıyla aynı yazılar
    if kind == "removed":
        return "event.machine_removed"
    if kind.endswith("_ok"):
        return "problem.%s.resolved" % kind[:-3]
    return "problem.%s.title" % kind


def build_mail(kind, machine_name, details, panel_url, params=None):
    # Başlık, düz metin ve HTML hâli. details: [(satır adının kodu, değer, yazı tipi sabit genişlikte mi)]
    # params: açıklama cümlesindeki değerler ({days} gibi)
    color = MAIL_BLUE if kind.endswith("_ok") or kind == "removed" else MAIL_GRAY
    title = text(mail_title_code(kind))
    sentence = text("mail.%s.sentence" % kind, dict(params or {}, machine=machine_name))
    tip = TEXTS.get("mail.%s.tip" % kind)
    now = datetime.now().strftime(TEXTS["mail.date_format"])
    rows = [(text(label), value, mono) for label, value, mono in
            [("mail.row.machine", machine_name, False)] + details + [("mail.row.time", now, False)]]
    footer = text("mail.footer")

    lines = [title, "", sentence, ""] + ["%s: %s" % (label, value) for label, value, _ in rows]
    if tip:
        lines += ["", "%s %s" % (text("mail.tip_label"), tip)]
    if panel_url:
        lines += ["", text("mail.panel_text", {"url": panel_url})]
    lines += ["", footer]

    e = html.escape
    bold_sentence = e(sentence).replace(e(machine_name), "<b>%s</b>" % e(machine_name), 1)
    table = "".join(
        '<tr><td style="padding:8px 10px;border-top:1px solid #e5e9ed;color:#5a6875;width:120px;'
        'white-space:nowrap;vertical-align:top">%s</td><td style="padding:8px 10px;border-top:1px solid #e5e9ed;'
        'vertical-align:top;%s">%s</td></tr>'
        % (e(label), "font-family:Consolas,monospace;font-size:13px;" if mono else "", e(str(value)))
        for label, value, mono in rows)
    tip_html = ('<div style="background:#f4f6f8;border-radius:8px;padding:12px 14px;font-size:14px;margin-top:4px">'
                '<b>%s</b> %s</div>' % (e(text("mail.tip_label")), e(tip))) if tip else ""
    button = ('<a href="%s" style="display:inline-block;background:#0f6e78;color:#ffffff;padding:10px 18px;'
              'border-radius:6px;font-weight:600;text-decoration:none;margin-top:16px">%s</a>'
              % (e(panel_url), e(text("mail.panel_link")))) if panel_url else ""
    body = (
        '<div style="background:#eef1f4;padding:24px 12px;font-family:Segoe UI,Arial,sans-serif">'
        '<div style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #d6dce2;border-radius:10px;overflow:hidden">'
        '<div style="background:%s;color:#ffffff;padding:18px 24px">'
        '<div style="font-size:20px;font-weight:700">%s</div>'
        '<div style="font-size:14px;opacity:.9;margin-top:4px">%s · %s</div></div>'
        '<div style="padding:22px 24px;color:#16202a;font-size:15px;line-height:1.55">%s'
        '<table style="border-collapse:collapse;width:100%%;margin:14px 0;font-size:14px">%s</table>%s%s</div>'
        '<div style="padding:14px 24px;font-size:12px;color:#5a6875;border-top:1px solid #e5e9ed;background:#fafbfc">'
        '%s</div></div></div>'
        % (color, e(title), e(machine_name), now, bold_sentence, table, tip_html, button, e(footer, quote=False)))
    return text("mail.subject", {"machine": machine_name, "title": title}), "\n".join(lines), body


def notification_settings():
    # notification.json: her seferinde okunur (değişince API'yi yeniden başlatmak gerekmesin). Okunamazsa None.
    try:
        with open(NOTIFICATION_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as error:
        log.warning("notification.json okunamadı: %s", error)
        return None


def notification_owner(account_id):
    # Bildirim sisteminde kanalların sahibi: hesap (başka projeler de aynı bildirim sistemini kullanabileceği için önekli)
    return "backup-account-%d" % account_id


def notification_request(settings, method, path, **arguments):
    # Bildirim API'sine istek (API anahtarı başlıkta). Ulaşılamazsa requests.RequestException.
    return requests.request(method, settings["url"].rstrip("/") + path, headers={"X-Api-Key": settings["api_key"]},
                            timeout=NOTIFICATION_TIMEOUT, **arguments)


def notification_failed_log(machine_id, account_id, kind, error):
    # Gönderilemeyen bildirim o makinenin loglarına ERROR satırı olarak yazılır (kod + değerler).
    # error: bildirim sisteminin hata kodu (invalid_channel, auth_failed ...) -> dil dosyasında notification.error.<kod>
    log.warning("Bildirim gönderilemedi (%s, %s): %s", machine_id, kind, error)
    if account_id is None:
        return   # makine artık bir hesapta değil: sadece API'nin kendi log'una
    error_connection = connect()
    with error_connection:
        error_connection.execute(
            "INSERT INTO logs (machine_id, account_id, time, level, code, params) VALUES (?, ?, ?, ?, ?, ?)",
            (machine_id, account_id, datetime.now().isoformat(timespec="milliseconds"), "ERROR",
             "log.notification_failed", json.dumps({"notification": {"code": mail_title_code(kind)},
                                                    "error": {"code": "notification.error.%s" % error}}))
        )
    error_connection.close()


def job_channel_ids(connection, machine_id, job_id):
    # Bildirimin gideceği kanallar. job_id varsa o işin kanalları, 0 ise makinenin bütün işlerinin kanalları
    if job_id:
        rows = connection.execute("SELECT channel_id FROM job_channels WHERE job_id = ?", (job_id,))
    else:
        rows = connection.execute(
            "SELECT DISTINCT job_channels.channel_id FROM job_channels JOIN jobs ON jobs.id = job_channels.job_id"
            " WHERE jobs.machine_id = ?", (machine_id,))
    return [row[0] for row in rows]


def notify(connection, account_id, machine_id, machine_name, kind, details=(), job_id=0, params=None):
    # Bildirim sistemine mesaj: işin (job_id) ya da makinenin bütün işlerinin kanallarına. Kanal yoksa gönderilmez.
    # İstek arka planda gönderilir: API'nin cevabı bildirim sistemini beklemesin.
    # Bildirim sistemi kabul etmezse ya da ulaşılamazsa makinenin loglarına yazılır, bildirim tekrar denenmez.
    channel_ids = job_channel_ids(connection, machine_id, job_id)
    if not channel_ids:
        return
    settings = notification_settings()
    if settings is None:
        notification_failed_log(machine_id, account_id, kind, "not_configured")
        return
    title, plain, body = build_mail(kind, machine_name, list(details), settings.get("panel_url"), params)
    message = {"owner": notification_owner(account_id), "channel_ids": channel_ids, "title": title, "text": plain,
               "html": body, "reference": "%s:%s" % (machine_id, kind), "callback_url": settings.get("callback_url")}

    def worker():
        try:
            response = notification_request(settings, "POST", "/messages", json=message)
        except requests.RequestException:
            notification_failed_log(machine_id, account_id, kind, "unreachable")
            return
        if response.status_code != 202:
            try:
                error = response.json().get("detail")
            except ValueError:
                error = None
            notification_failed_log(machine_id, account_id, kind, error if isinstance(error, str) else "rejected")

    threading.Thread(target=worker, daemon=True).start()


def add_event(connection, account_id, machine_id, kind, job=None, params=None, time=None):
    # Genel bakıştaki olay akışına bir satır: cümle değil olayın türü ve değerleri (panel dil dosyasından yazar)
    connection.execute(
        "INSERT INTO events (account_id, machine_id, time, kind, job, params) VALUES (?, ?, ?, ?, ?, ?)",
        (account_id, machine_id, time or datetime.now().isoformat(timespec="seconds"), kind, job, json.dumps(params or {}))
    )


def open_problem(connection, account_id, machine_id, machine_name, kind, job_id, job_text, details, params, service_time=None):
    # Sorun zaten açıksa hiçbir şey yapma (sorun başına tek mail).
    # job_id: sorunun işi (makinenin kendisiyle ilgili sorunda 0); job_text: olay akışı için "kaynak -> hedef"
    # details: mail için satırlar; params: panel için değerler (panel cümleyi dil dosyasından kurar)
    cursor = connection.execute(
        "INSERT OR IGNORE INTO problems (machine_id, kind, job_id, opened_at, params, service_time) VALUES (?, ?, ?, ?, ?, ?)",
        (machine_id, kind, job_id, datetime.now().isoformat(timespec="seconds"), json.dumps(params), service_time)
    )
    if cursor.rowcount:
        notify(connection, account_id, machine_id, machine_name, kind, details, job_id, params)
        add_event(connection, account_id, machine_id, "problem", job_text, dict(params, problem=kind))


def close_problem(connection, account_id, machine_id, machine_name, kind, job_id, job_text, details):
    # Sorun açıksa kapat ve "düzeldi" maili gönder (sorunun ne kadar sürdüğüyle)
    row = connection.execute("SELECT opened_at FROM problems WHERE machine_id = ? AND kind = ? AND job_id = ?",
                             (machine_id, kind, job_id)).fetchone()
    if row is None:
        return
    connection.execute("DELETE FROM problems WHERE machine_id = ? AND kind = ? AND job_id = ?",
                       (machine_id, kind, job_id))
    seconds = (datetime.now() - datetime.fromisoformat(row[0])).total_seconds()
    notify(connection, account_id, machine_id, machine_name, kind + "_ok",
           list(details) + [("mail.row.duration", format_duration(seconds), False)], job_id)
    add_event(connection, account_id, machine_id, "resolved", job_text, {"problem": kind, "seconds": int(seconds)})


def schedule_gap_days(schedule):
    # İşin normalde iki çalışması arasındaki en uzun süre (gün)
    if schedule.get("type") == "interval":
        return schedule.get("minutes", 0) / 1440
    if schedule.get("type") == "weekly":
        order = ["pzt", "sal", "car", "per", "cum", "cmt", "paz"]
        days = sorted(order.index(d) for d in schedule.get("days", []) if d in order)
        if len(days) <= 1:
            return 7
        return max((days[(i + 1) % len(days)] - day) % 7 or 7 for i, day in enumerate(days))
    return 1   # daily


def check_status(connection, machine_id, status):
    # Servisin gönderdiği durumdan sorunları bul: açılan sorun için mail, düzelen sorun için mail
    row = connection.execute("SELECT account_id, name FROM machines WHERE id = ?", (machine_id,)).fetchone()
    account_id, name = row
    if account_id is None:
        return   # hesaba bağlı olmayan makine için bildirim yok

    close_problem(connection, account_id, machine_id, name, "offline", 0, "", [])

    # İşler numarasıyla (id) tanınır. Numarası olmayan ya da bu makinede artık olmayan (silinmiş) iş atlanır:
    # servis işlerin son hâlini API'den alana kadar silinen işi bir süre daha bildirebilir.
    target_types = {job_id: target_type for job_id, target_type in connection.execute(
        "SELECT id, target_type FROM jobs WHERE machine_id = ?", (machine_id,))}
    now = datetime.now()
    for job in status.get("jobs", []):
        job_id = job.get("id")
        if job_id not in target_types:
            continue
        key = job["source"] + " -> " + job["target"]   # olay akışında ve mailde görünen yazı
        # Hedef türünün adı: dil dosyasından (target.<tür>.label)
        target_type = target_types[job_id]
        target_label = TEXTS.get("target.%s.label" % target_type, "")
        job_rows = [("mail.row.source", job["source"], True),
                    ("mail.row.target", job["target"] + (" (%s)" % target_label if target_label else ""), True)]
        # Hata servisten kod + değer olarak gelir: mail için cümleye çevrilir, panele kod olarak gider
        reason = [("mail.row.reason", turkish_error(error_text(job["last_error"])), False)] if job.get("last_error") else []
        error = {"error": job["last_error"]} if job.get("last_error") else {}
        result = job.get("last_result")
        state = job.get("state")

        # Çalışma geçmişi: başlayan ve biten her çalışma kaydedilir (Genel bakış)
        connection.execute(
            "INSERT OR IGNORE INTO job_health (job_id, machine_id, first_seen) VALUES (?, ?, ?)",
            (job_id, machine_id, now.isoformat(timespec="seconds"))
        )
        last_started = connection.execute("SELECT last_started FROM job_health WHERE job_id = ?",
                                          (job_id,)).fetchone()[0]
        if state == "running" and job.get("last_run") and job["last_run"] != last_started:
            connection.execute("UPDATE job_health SET last_started = ? WHERE job_id = ?",
                               (job["last_run"], job_id))
            add_event(connection, account_id, machine_id, "run_started", key, time=job["last_run"])
        if result and result.get("finished"):
            cursor = connection.execute(
                "INSERT OR IGNORE INTO runs (machine_id, job_id, started, finished, files, failed) VALUES (?, ?, ?, ?, ?, ?)",
                (machine_id, job_id, job.get("last_run") or result["finished"], result["finished"], result["files"], result["failed"])
            )
            if cursor.rowcount and result["failed"] == 0:
                add_event(connection, account_id, machine_id, "run_ok", key, {"files": result["files"]}, result["finished"])
            elif cursor.rowcount and state != "waiting_retry":
                add_event(connection, account_id, machine_id, "run_failed", key,
                          {"files": result["files"], "failed": result["failed"]}, result["finished"])

        # A: tüm denemelerden sonra hatalı dosya kaldı
        if result and result["failed"] > 0 and state not in ("running", "waiting_retry"):
            open_problem(connection, account_id, machine_id, name, "job_failed", job_id, key,
                         job_rows + [("mail.row.result", text("problem.job_failed.detail",
                                                              {"files": result["files"], "failed": result["failed"]}), False)]
                         + reason, dict(error, files=result["files"], failed=result["failed"]))
        elif result and result["failed"] == 0:
            close_problem(connection, account_id, machine_id, name, "job_failed", job_id, key, job_rows)

        # C: iş başlayamıyor (kaynak/hedef erişilemiyor, token geçersiz).
        # Sorun ancak iş gerçekten başlayınca kapanır: çalışıyorsa ya da son başlama zamanı sorunun açıldığı andan
        # sonraysa (ikisi de servisin saatiyle). İş düzenlenince servis yeni yolu henüz denememiş olabilir; yeni yol
        # daha önce çalışmışsa bile o eski çalışma sorunu kapatmaz.
        if state == "waiting_access":
            open_problem(connection, account_id, machine_id, name, "no_access", job_id, key, job_rows + reason, error,
                         status.get("updated"))
        else:
            row = connection.execute(
                "SELECT service_time FROM problems WHERE machine_id = ? AND kind = 'no_access' AND job_id = ?",
                (machine_id, job_id)).fetchone()
            if row and (state == "running" or (job.get("last_run") and job["last_run"] > (row[0] or ""))):
                close_problem(connection, account_id, machine_id, name, "no_access", job_id, key, job_rows)

        # D: hedef diskte yer kalmadı
        if isinstance(job.get("last_error"), dict) and job["last_error"].get("code") == "error.disk_full":
            open_problem(connection, account_id, machine_id, name, "disk_full", job_id, key, job_rows + reason, error)
        else:
            close_problem(connection, account_id, machine_id, name, "disk_full", job_id, key, job_rows)

        # E: iş uzun süredir hiç başarılı olmadı
        first_seen, last_success, last_finished = connection.execute(
            "SELECT first_seen, last_success, last_finished FROM job_health WHERE job_id = ?", (job_id,)
        ).fetchone()
        if result and result["failed"] == 0 and result["finished"] != last_finished:
            last_success = now.isoformat(timespec="seconds")
            connection.execute("UPDATE job_health SET last_success = ?, last_finished = ? WHERE job_id = ?",
                               (last_success, result["finished"], job_id))
            close_problem(connection, account_id, machine_id, name, "no_success", job_id, key, job_rows)
        gap = schedule_gap_days(job.get("schedule", {}))
        limit = timedelta(days=NO_SUCCESS_DAYS if gap <= NO_SUCCESS_DAYS else 2 * gap)
        if now - datetime.fromisoformat(last_success or first_seen) > limit:
            open_problem(connection, account_id, machine_id, name, "no_success", job_id, key,
                         job_rows + reason, {"days": limit.days})


def last_due_time(schedule, last_run, now):
    # İşin en son ne zaman çalışması gerekiyordu (servisin zamanlama kuralıyla aynı). Bilinemiyorsa None.
    if schedule.get("type") == "interval":
        if last_run is None:
            return None   # iş hiç çalışmamış: ne zaman çalışacağı bilinmiyor
        due = last_run + timedelta(minutes=schedule.get("minutes", 0))
        return due if due <= now else None
    if schedule.get("type") in ("daily", "weekly"):
        hour, minute = (int(x) for x in schedule.get("time", "00:00").split(":"))
        for back in range(8):
            day = now - timedelta(days=back)
            if schedule["type"] == "weekly" and DAYS[day.weekday()] not in schedule.get("days", []):
                continue
            due = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if due <= now:
                return due
    return None


def check_offline():
    # B: bir işin zamanı geldikten 10 dakika sonra makineden hâlâ hiç haber yoksa
    # (işin zamanından beri tek bir durum bile gelmediyse) "ulaşılamıyor".
    # Makine tekrar durum gönderince sorun kapanır (check_status) ve "tekrar çevrimiçi" maili gider.
    now = datetime.now()
    connection = connect()
    machines = connection.execute(
        "SELECT machines.id, machines.account_id, machines.name, machine_status.updated_at, machine_status.status"
        " FROM machines JOIN machine_status ON machine_status.machine_id = machines.id"
        " WHERE machines.account_id IS NOT NULL"
    ).fetchall()
    with connection:
        for machine_id, account_id, name, updated_at, status in machines:
            last_seen = datetime.fromisoformat(updated_at)
            last_runs = {job.get("id"): job.get("last_run") for job in json.loads(status).get("jobs", [])}
            missed = []
            for job_id, source, target, schedule in connection.execute(
                    "SELECT id, source, target, schedule FROM jobs WHERE machine_id = ?", (machine_id,)).fetchall():
                last_run = last_runs.get(job_id)
                due = last_due_time(json.loads(schedule), datetime.fromisoformat(last_run) if last_run else None, now)
                if due is not None and last_seen < due and now - due >= OFFLINE_AFTER:
                    missed.append((due, source, target))
            if missed:
                due, source, target = min(missed)   # zamanı ilk geçen iş
                open_problem(connection, account_id, machine_id, name, "offline", 0, "", [
                    ("mail.row.source", source, True), ("mail.row.target", target, True),
                    ("mail.row.due", due.strftime(TEXTS["mail.date_format"]), False),
                    ("mail.row.last_seen", last_seen.strftime(TEXTS["mail.date_format"]), False)],
                    {"due": due.isoformat(timespec="minutes"), "last_seen": last_seen.isoformat(timespec="minutes")})
    connection.close()


def offline_loop():
    while True:
        time.sleep(OFFLINE_CHECK_SECONDS)
        try:
            check_offline()
        except Exception:
            log.exception("Ulaşılamıyor kontrolü başarısız")


# ---------------- Genel bakış ----------------
@app.get("/overview")
def overview(day: Optional[str] = None, account_id: int = Depends(require_login)):
    # Panel: açık sorunlar, son 14 günün çalışmaları ve seçilen günün olayları (gün: YYYY-AA-GG, boşsa bugün).
    # "now": API'nin saati; panel "son haber" ve zaman çizelgesini buna göre hesaplar.
    now = datetime.now()
    day = day or now.strftime("%Y-%m-%d")
    own = "SELECT id FROM machines WHERE account_id = ?"
    connection = connect()
    problems = connection.execute(
        # job: işin şu anki "kaynak -> hedef" yazısı (makinenin kendisiyle ilgili sorunda boş)
        "SELECT problems.machine_id, machines.name, problems.kind, problems.job_id,"
        " COALESCE(jobs.source || ' -> ' || jobs.target, ''), problems.opened_at, problems.params"
        " FROM problems JOIN machines ON machines.id = problems.machine_id LEFT JOIN jobs ON jobs.id = problems.job_id"
        " WHERE machines.account_id = ? ORDER BY problems.opened_at", (account_id,)
    ).fetchall()
    since = min((now - timedelta(days=14)).strftime("%Y-%m-%dT00:00:00"), day + "T00:00:00")   # 14 gün ya da seçilen gün
    runs = connection.execute(
        "SELECT machine_id, job_id, started, finished, files, failed FROM runs"
        " WHERE machine_id IN (%s) AND finished >= ? ORDER BY finished" % own, (account_id, since)
    ).fetchall()
    events = connection.execute(
        "SELECT events.machine_id, machines.name, events.time, events.kind, events.job, events.params"
        " FROM events LEFT JOIN machines ON machines.id = events.machine_id"
        " WHERE events.account_id = ? AND events.time >= ? AND events.time < ? ORDER BY events.time DESC, events.id DESC",
        (account_id, day + "T00:00:00", day + "T99")
    ).fetchall()
    connection.close()
    return {
        "now": now.isoformat(timespec="seconds"),
        "problems": [{"machine_id": m, "machine_name": n, "kind": k, "job_id": i, "job": j, "opened_at": o,
                      "params": json.loads(p) if p else {}} for m, n, k, i, j, o, p in problems],
        "runs": [{"machine_id": m, "job_id": j, "started": s, "finished": f, "files": fi, "failed": fa}
                 for m, j, s, f, fi, fa in runs],
        "events": [{"machine_id": m, "machine_name": n, "time": t, "kind": k, "job": j,
                    "params": json.loads(p) if p else {}} for m, n, t, k, j, p in events],
    }


# ---------------- Ayarlar ----------------
@app.get("/account")
def get_account(account_id: int = Depends(require_login)):
    # Panel: hesabın kullanıcı adı
    connection = connect()
    username = connection.execute("SELECT username FROM accounts WHERE id = ?", (account_id,)).fetchone()[0]
    connection.close()
    return {"username": username}


@app.put("/account/password")
def change_password(body: dict = Body(), session: Optional[str] = Cookie(None)):
    # Panel: Body {"current", "new"}. Mevcut şifre doğru olmalı; yeni şifre en az 8 karakter.
    # Başarılı olursa bu hesabın diğer açık oturumları kapatılır (bu oturum açık kalır).
    account_id = require_login(session)
    now = datetime.now()
    if PASSWORD_BLOCKED.get(account_id, now) > now:
        raise HTTPException(429, "too_many_attempts")
    current, new = body.get("current"), body.get("new")
    if not isinstance(current, str) or not isinstance(new, str):
        raise HTTPException(400, "password_not_text")
    connection = connect()
    salt, iterations, stored_hash = connection.execute(
        "SELECT salt, iterations, hash FROM accounts WHERE id = ?", (account_id,)
    ).fetchone()
    digest = hashlib.pbkdf2_hmac("sha256", current.encode("utf-8"), bytes.fromhex(salt), iterations).hex()
    if not hmac.compare_digest(digest, stored_hash):
        connection.close()
        fails = [t for t in PASSWORD_FAILS.get(account_id, []) if now - t < LOGIN_FAIL_WINDOW] + [now]
        if len(fails) >= LOGIN_MAX_FAILS:
            PASSWORD_BLOCKED[account_id] = now + LOGIN_BLOCK
            fails = []
        PASSWORD_FAILS[account_id] = fails
        raise HTTPException(400, "wrong_current_password")
    PASSWORD_FAILS.pop(account_id, None)   # mevcut şifre doğru: sayaç sıfırlanır
    if len(new) < PASSWORD_MIN_LENGTH:
        connection.close()
        raise HTTPException(400, "new_password_too_short")
    new_salt = secrets.token_bytes(16)
    new_hash = hashlib.pbkdf2_hmac("sha256", new.encode("utf-8"), new_salt, PASSWORD_ITERATIONS).hex()
    with connection:
        connection.execute("UPDATE accounts SET salt = ?, iterations = ?, hash = ? WHERE id = ?",
                           (new_salt.hex(), PASSWORD_ITERATIONS, new_hash, account_id))
    connection.close()
    for token in [t for t, owner in SESSIONS.items() if owner == account_id and t != session]:
        del SESSIONS[token]
    return {"changed": True}


# ---------------- Bildirim kanalları (panel -> API -> bildirim sistemi) ----------------
# Panel bildirim sistemiyle doğrudan konuşmaz: API araya girer (proxy), hesabı (owner) kendisi ekler
# ve API anahtarını panele göstermez. Bildirim sisteminin hata kodları olduğu gibi panele gider;
# API'nin kendi hata kodları da aynı biçimde (dil dosyasında hepsi notification.error.<kod>).
def notification_proxy(method, path, **arguments):
    settings = notification_settings()
    if settings is None:
        raise HTTPException(503, "not_configured")
    try:
        response = notification_request(settings, method, path, **arguments)
    except requests.RequestException:
        raise HTTPException(503, "unreachable")
    if response.status_code == 401:
        # Bildirim sistemi API anahtarını kabul etmedi: panelin oturumuyla ilgisi yok, 401 olarak gitmesin
        raise HTTPException(502, "invalid_api_key")
    try:
        content = response.json()
    except ValueError:
        raise HTTPException(502, "bad_response")
    if response.status_code >= 400:
        raise HTTPException(response.status_code, content.get("detail") if isinstance(content, dict) else None)
    return content


@app.get("/notification/types")
def get_notification_types(account_id: int = Depends(require_login)):
    # Panel: kullanılabilir kanal türleri (bildirim sisteminde açık olanlar)
    return notification_proxy("GET", "/types")


@app.get("/notification/channels")
def get_notification_channels(account_id: int = Depends(require_login)):
    # Panel: bu hesabın kanalları
    return notification_proxy("GET", "/channels", params={"owner": notification_owner(account_id)})


@app.post("/notification/channels", status_code=201)
def add_notification_channel(body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"type", "address", "name"} -> yeni kanal ({"id"})
    return notification_proxy("POST", "/channels", json={"owner": notification_owner(account_id),
                                                         "type": body.get("type"), "address": body.get("address"),
                                                         "name": body.get("name") or ""})


@app.put("/notification/channels/{channel_id}")
def update_notification_channel(channel_id: str, body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"type", "address", "name"}
    return notification_proxy("PUT", "/channels/" + channel_id, params={"owner": notification_owner(account_id)},
                              json={"type": body.get("type"), "address": body.get("address"),
                                    "name": body.get("name") or ""})


@app.delete("/notification/channels/{channel_id}")
def delete_notification_channel(channel_id: str, account_id: int = Depends(require_login)):
    # Panel: kanalı sil; bu hesabın işlerinden de çıkarılır
    result = notification_proxy("DELETE", "/channels/" + channel_id, params={"owner": notification_owner(account_id)})
    connection = connect()
    with connection:
        connection.execute(
            "DELETE FROM job_channels WHERE channel_id = ? AND job_id IN"
            " (SELECT id FROM jobs WHERE machine_id IN (SELECT id FROM machines WHERE account_id = ?))",
            (channel_id, account_id))
    connection.close()
    return result


@app.post("/notification/callback")
async def notification_callback(request: Request, x_signature: Optional[str] = Header(None)):
    # Bildirim sistemi: bir mesajın sonucu {"id", "reference", "status", "error"}. Giriş yok; imza (X-Signature)
    # gövdenin callback_secret ile HMAC-SHA256'sı olmalı. Gönderilemeyen (failed) mesaj makinenin loglarına yazılır.
    # reference: "<makine_id>:<tür>"
    body = await request.body()
    settings = notification_settings()
    secret = (settings or {}).get("callback_secret")
    if not secret or not x_signature:
        raise HTTPException(401, "invalid_signature")
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, x_signature):
        raise HTTPException(401, "invalid_signature")
    try:
        result = json.loads(body)
        machine_id, kind = result["reference"].rsplit(":", 1)
    except (ValueError, KeyError, AttributeError):
        raise HTTPException(400, "invalid_callback")
    if result.get("status") == "failed":
        connection = connect()
        row = connection.execute("SELECT account_id FROM machines WHERE id = ?", (machine_id,)).fetchone()
        connection.close()
        notification_failed_log(machine_id, row[0] if row else None, kind, result.get("error") or "unknown")
    return {"received": True}