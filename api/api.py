import asyncio
import base64
import contextvars
import hashlib
import hmac
import html
import io
import json
import logging
import os
import random
import re
import secrets
import struct
import tarfile
import threading
import time
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import requests
from fastapi import Body, Cookie, Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Text, case, cast, delete, event, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

# Veritabanı bağlantısı ve tablolar models.py'de (SQLAlchemy)
from models import (Account, AuditEntry, AuthCode, CatalogRun, ChannelCheck, CloudAccount, EnrollCode, Event, Job, JobArchive, JobChannel, JobHealth, Log,
                    LoginSession, Operator, OperatorSession, Machine, NotificationRule, BackupKey, WatchState, ExpectedDeletion, DeletedCopy, MachineStatus, Problem, RemovalCode, RestoreRequest, Run, Session, TrustedDevice)
import cloud   # şirketlerin bulut hesaplarının token'ları (şifreli)

LOG_RETENTION_DAYS = 30   # API'de kaç günlük log tutulacak
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")   # panel: index.html, style.css, app.js, fonts/
RESTORE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "restore_tmp")   # servisten gelen dosyalar, indirilene kadar
PASSWORD_ITERATIONS = 600_000   # şifre hash'i kaç tur hesaplanır: tahmin denemelerini yavaşlatır (create_account.py de kullanır)
PASSWORD_MIN_LENGTH = 8         # yeni şifre en az kaç karakter olmalı (create_account.py de kullanır)
LANG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang")
ROOT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LINUX_SERVICE_DIR = os.path.join(ROOT_DIR, "linux-service")   # Linux kurulumunun indirdiği servis dosyaları
DOWNLOADS_DIR = os.path.join(ROOT_DIR, "downloads")           # kurulum dosyaları (Git'te değil): Windows setup, Linux paketi
WINDOWS_SETUP = "superbackup-setup.exe"
LINUX_PACKAGE = "superbackup-linux.tar.gz"


# ---------------- Diller ----------------
# Her dil lang/ klasöründe tek bir dosya: en.json, tr.json ... Dosyanın adı dilin kodu, içindeki
# "language.name" dilin kendi dilindeki adı (panelde seçicide görünür). Yeni dil eklemek için klasöre bir dosya
# koymak yeter: dosyalar birkaç saniyede bir kontrol edilir, API'yi yeniden başlatmak gerekmez.
# Varsayılan dil lang/language.json'da: {"default": "en"}. Giriş öncesi ekranlar ve dili seçilmemiş
# hesaplar bu dili kullanır. Bir dilde eksik olan yazı varsayılan dilden alınır.
LANG_CHECK_SECONDS = 5
_languages = {}         # dil kodu -> (dosyanın değişme zamanı, yazılar)
_languages_checked = 0  # dosyaların en son ne zaman kontrol edildiği


def languages():
    # Bütün diller: {kod: yazılar}. Dosyalar en fazla 5 saniyede bir yeniden kontrol edilir.
    global _languages_checked
    if time.time() - _languages_checked >= LANG_CHECK_SECONDS:
        _languages_checked = time.time()
        found = {}
        for name in sorted(os.listdir(LANG_DIR)):
            if not name.endswith(".json") or name == "language.json":
                continue
            path = os.path.join(LANG_DIR, name)
            code = name[:-len(".json")]
            try:
                changed = os.path.getmtime(path)
                if code not in _languages or _languages[code][0] != changed:
                    with open(path, encoding="utf-8") as f:
                        _languages[code] = (changed, json.load(f))
                found[code] = _languages[code]
            except (OSError, ValueError) as error:
                log.warning("Could not read the language file (%s): %s", name, error)
        _languages.clear()
        _languages.update(found)
    return {code: texts for code, (_, texts) in _languages.items()}


def default_language():
    try:
        with open(os.path.join(LANG_DIR, "language.json"), encoding="utf-8") as f:
            return json.load(f)["default"]
    except (OSError, ValueError, KeyError):
        return "en"


def language_or_default(code):
    # Dil yoksa (dosyası silinmiş, hesapta seçilmemiş) varsayılan dil
    return code if code in languages() else default_language()


def texts(lang=None):
    return languages().get(language_or_default(lang), {})


def text(code, params=None, lang=None):
    # Kod + değerlerden cümle (panelin t() fonksiyonunun aynısı): "{ad}" yerlerine değerler konur.
    # Değer de bir kod + değer ise ({"code", "params"}) önce o yazıya çevrilir.
    sentence = texts(lang).get(code)
    if sentence is None:
        sentence = texts().get(code, code)   # bu dilde yoksa varsayılan dilden
    for name, value in (params or {}).items():
        if isinstance(value, dict) and "code" in value:
            value = error_text(value, lang)
        sentence = sentence.replace("{%s}" % name, str(value))
    return sentence


def error_text(error, lang=None):
    # Servisten gelen hata ({"code", "params"}) -> cümle. İşletim sistemi hatası: dil dosyasında
    # errno'sunun karşılığı varsa o, yoksa hatanın kendi yazısı. Eski biçim (düz yazı) olduğu gibi.
    if not isinstance(error, dict):
        return error
    params = error.get("params") or {}
    if error.get("code") == "error.os":
        reason = texts(lang).get("errno.%s" % params.get("errno"))
        if reason is None:
            return params.get("text", "")
        return text("error.os_path", {"reason": reason, "path": params["path"]}, lang) if params.get("path") else reason
    return text(error.get("code", ""), params, lang)


def account_language(db, account_id):
    account = db.get(Account, account_id) if account_id else None
    return language_or_default(account.language if account else None)


# Hedef türlerinin yazı olmayan bilgileri (local_path: hedef bu bilgisayardaki bir klasör mü); panel okur.
# Türlerin yazıları (ad, alan yazısı, örnek yol, hataları) dil dosyasında: target.<tür>.label ... (API açılırken bir kez)
TARGETS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "targets.json")
with open(TARGETS_PATH, encoding="utf-8") as f:
    TARGET_TYPES = json.load(f)

@asynccontextmanager
async def lifespan(app):
    # API başlayınca: makinelerin son durumu belleğe yüklenir, ulaşılamayan makineleri dakikada bir kontrol eden
    # arka plan görevi başlar
    global ws_loop
    ws_loop = asyncio.get_running_loop()   # zil (ring) başka thread'lerden bu döngüye iş bırakır
    load_live_status()
    threading.Thread(target=offline_loop, daemon=True).start()
    yield


# CORS yok: panel API'nin kendi adresinden açılıyor, başka sitelerin sayfaları API'nin cevaplarını okuyamaz
# /docs, /redoc ve /openapi.json kapalı: API'nin bütün adreslerini dışarıya listelemesin
app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def panel_no_cache(request: Request, call_next):
    # Panelin dosyaları (sayfa, app.js, style.css): tarayıcı her açılışta değişip değişmediğini sorsun.
    # Değişmediyse sunucu sadece "aynı" der (304), dosya tekrar inmez; değiştiyse yenisi gelir.
    # Böylece güncellemeden sonra eski app.js önbellekten açılmaz (Ctrl+F5 gerekmez).
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-cache"
    # Tarayıcıya kurallar: sayfa sadece bu sunucudan gelen betiği çalıştırır (araya sokulan bir <script> ya da
    # onclick="..." çalışmaz), sadece bu sunucuya istek atar, başka sitenin içinde gösterilmez
    response.headers["Content-Security-Policy"] = CSP
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
    return response


CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
       "frame-ancestors 'none'")


# ---------------- "Kim ne yaptı" (denetim kaydı) ----------------
# Girişler, ayar değişiklikleri ve riskli işlemler audit_log tablosuna yazılır; yönetim panelinde görünür (şirketler
# görmez). Dosya adları ve içerikleri yazılmaz: sadece ne olduğu, hangi iş ya da makine, kim ve nereden (IP).
# İsteğin IP'si her istekte REQUEST_IP'ye konur: audit() endpoint'e parametre eklemeden okur.
# 1 yıldan eski kayıtlar her gün silinir (cleanup_audit).
AUDIT_RETENTION = timedelta(days=365)
REQUEST_IP = contextvars.ContextVar("request_ip", default=None)


@app.middleware("http")
async def remember_request_ip(request: Request, call_next):
    REQUEST_IP.set(request.client.host if request.client else None)
    return await call_next(request)


def audit(action, account_id=None, risky=False, actor=None, operator=None, db=None, **params):
    # Kayda bir satır. db verilirse o işlemin içinde yazılır (işlem geri alınırsa kayıt da gider); verilmezse kendi
    # oturumunda. actor boşsa hesabın o anki kullanıcı adı. Kayıt yazılamazsa istek bozulmaz, API loguna yazılır.
    def write(session):
        name = actor
        if name is None and account_id:
            account = session.get(Account, account_id)
            name = account.username if account else None
        session.add(AuditEntry(time=datetime.now().isoformat(timespec="seconds"), account_id=account_id,
                               operator=operator, actor=name, action=action,
                               params={k: v for k, v in params.items() if v is not None} or None,
                               ip=REQUEST_IP.get(), risky=1 if risky else 0))
    try:
        if db is not None:
            write(db)
        else:
            with Session() as session, session.begin():
                write(session)
    except Exception:
        log.exception("Could not write the audit entry %s", action)


def audit_job(db, job):
    # Kayıtta işin adı: "makine: kaynak -> hedef" (iş sonradan değişse de kayıt o anki hâlini gösterir)
    machine = db.get(Machine, job.machine_id)
    return "%s: %s -> %s" % (machine.name if machine else "?", job.source, job.target)


def account_id_for(username):
    with Session() as db:
        return db.scalar(select(Account.id).where(Account.username == username))


def cleanup_audit():
    with Session() as db, db.begin():
        db.execute(delete(AuditEntry).where(
            AuditEntry.time < (datetime.now() - AUDIT_RETENTION).isoformat(timespec="seconds")))


def compute_panel_version():
    # Panelin sürümü: web klasöründeki dosyaların adı, boyutu ve değişme zamanından. Değişmişse (sunucu güncellendi)
    # açık panellerde "Yeni sürüm var, Yenile" şeridi çıkar. Pull yeterli, yeniden başlatma gerekmez.
    parts = []
    for folder, _, names in sorted(os.walk(WEB_DIR)):
        for name in sorted(names):
            try:
                info = os.stat(os.path.join(folder, name))
            except OSError:
                continue
            parts.append("%s:%d:%d" % (os.path.relpath(os.path.join(folder, name), WEB_DIR), info.st_size, info.st_mtime_ns))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


# Sekmeler sürümü sormaz: API dakikada bir kendisi bakar (offline_loop), değişince panellere "version" zili çalar.
# SSE'ye bağlanamayan panel eskisi gibi /panel-version'ı sorar (cevap bu önbellekten).
_panel_version = None


def current_panel_version():
    global _panel_version
    if _panel_version is None:
        _panel_version = compute_panel_version()
    return _panel_version


def check_panel_version():
    global _panel_version
    version = compute_panel_version()
    if _panel_version is not None and version != _panel_version and ws_loop is not None:
        _panel_version = version
        ws_loop.call_soon_threadsafe(panel_put_all, "version")
    _panel_version = version


@app.get("/panel-version")
def panel_version(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"version": current_panel_version()}


@app.get("/")
def web():
    # Tarayıcıda API'nin adresi açılınca arayüzü gönder
    return FileResponse(os.path.join(WEB_DIR, "index.html"))


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    # Sekme simgesi ("B." logosu). Tarayıcılar sayfa simge belirtmese de /favicon.ico'yu ister
    return FileResponse(os.path.join(WEB_DIR, "favicon.svg"), media_type="image/svg+xml")


@app.get("/lang")
def get_language(code: Optional[str] = None):
    # Panelin yazıları: istenen dil (?code=tr), yoksa varsayılan dil. Giriş ekranının yazıları da buradan
    # geldiği için giriş istemez. Bu dilde eksik yazılar varsayılan dilden tamamlanır.
    # languages: seçici için bütün diller [{code, name}]
    lang = language_or_default(code)
    return {"language": lang, "texts": dict(texts(), **texts(lang)), "default": default_language(),
            "languages": [{"code": c, "name": t.get("language.name", c)} for c, t in sorted(languages().items())]}


# ---------------- Kurulum dosyaları ----------------
# Giriş istemez: kurulum dosyaları herkese açık, makineyi hesaba ekleyen şey kurulum kodu.
@app.get("/install.sh")
def linux_install_script(request: Request):
    # Linux kurulumu: curl -fsSL https://<sunucu>/install.sh | sudo bash -s <kod>
    # Betiğin içine API'nin adresi yazılır (isteğin geldiği adres): servis aynı adrese bağlanır
    with open(os.path.join(LINUX_SERVICE_DIR, "install.sh"), encoding="utf-8") as f:
        script = f.read().replace("\r\n", "\n")   # Windows'ta CRLF'e dönmüşse bash çalıştıramaz
    return PlainTextResponse(script.replace("__API_URL__", str(request.base_url).rstrip("/")),
                             media_type="text/x-shellscript")


@app.get("/downloads/" + LINUX_PACKAGE)
def linux_service_package():
    # Linux servisi (install.sh indirir): derlenmiş program. Sunucuda linux-service/build.sh üretip downloads/
    # klasörüne koyar; makineye .py dosyası gitmez.
    # Derlenmiş paket henüz yoksa (build.sh çalıştırılmadı) eskisi gibi .py dosyaları gönderilir; install.sh ikisini de
    # kurabilir. Makineye özel dosyalar (machine.json, config.json, loglar) hiçbir zaman gönderilmez.
    path = os.path.join(DOWNLOADS_DIR, LINUX_PACKAGE)
    if os.path.exists(path):
        return FileResponse(path, filename=LINUX_PACKAGE)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name in ("service.py", "requirements.txt"):
            archive.add(os.path.join(LINUX_SERVICE_DIR, name), arcname=name)
        targets = os.path.join(LINUX_SERVICE_DIR, "targets")
        for folder, _, files in os.walk(targets):
            for name in sorted(files):
                if name.endswith(".py"):
                    path = os.path.join(folder, name)
                    archive.add(path, arcname=os.path.relpath(path, LINUX_SERVICE_DIR))
    return Response(buffer.getvalue(), media_type="application/gzip",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % LINUX_PACKAGE})


@app.get("/downloads/" + WINDOWS_SETUP)
def windows_setup():
    # Windows kurulum dosyası: Windows'ta derlenip sunucuda downloads/ klasörüne konur
    path = os.path.join(DOWNLOADS_DIR, WINDOWS_SETUP)
    if not os.path.exists(path):
        raise HTTPException(404, "setup_not_available")
    return FileResponse(path, filename=WINDOWS_SETUP)


@app.get("/downloads/{name}.sig.json")
def release_signature(name: str):
    # İmza dosyası (servis güncellemesi; isteyen kendisi de kontrol edebilir)
    if name not in RELEASE_FILES.values():
        raise HTTPException(404, "not_found")
    path = os.path.join(DOWNLOADS_DIR, name + ".sig.json")
    if not os.path.exists(path):
        raise HTTPException(404, "not_found")
    return FileResponse(path, media_type="application/json")


# Panelin stil, kod ve yazı tipi dosyaları: /assets/style.css, /assets/app.js, /assets/fonts/...
app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")


# ---------------- Giriş, kayıt ve oturumlar ----------------
# Oturum: giriş yapılınca rastgele bir anahtar tarayıcıya "session" çereziyle verilir. Veritabanında (sessions)
# anahtarın kendisi değil SHA-256 hash'i durur. 7 gün kullanılmayan oturum kapanır.
# E-posta kodları: kayıtta e-posta doğrulama (verify), tanınmayan tarayıcıdan girişte (login) ve şifre
# sıfırlamada (reset) e-postaya 6 haneli kod gider. Kodun hangi tarayıcıya ait olduğu "pending" çerezindeki
# biletten (ticket) bilinir; kodun hash'i bilete bağlıdır (bilet olmadan veritabanındaki hash'ten kod bulunamaz).
# Hatırlanan tarayıcı: girişte "30 gün hatırla" seçildiyse "device" çereziyle 30 gün kod sorulmaz.
SESSION_IDLE = timedelta(days=7)          # bu kadar kullanılmayan oturum kapanır
SESSION_TOUCH = timedelta(minutes=5)      # son kullanım zamanı en fazla 5 dakikada bir yazılır (her istekte değil)
DEVICE_LIFETIME = timedelta(days=30)      # hatırlanan tarayıcı
CODE_LIFETIME = timedelta(minutes=15)     # e-posta kodu
CODE_MAX_ATTEMPTS = 5                     # bir kod için en fazla yanlış deneme
CODE_RESEND_AFTER = 60                    # "tekrar gönder" en erken kaç saniye sonra
UNVERIFIED_LIFETIME = timedelta(hours=24) # e-postası doğrulanmayan hesap bu süreden sonra silinir
PENDING_COOKIE_SECONDS = 3600
# httponly: sayfadaki JavaScript çerezi okuyamaz; secure: sadece HTTPS'te gönderilir;
# samesite=strict: başka bir siteden gelen isteklere çerez eklenmez
COOKIE = {"httponly": True, "secure": True, "samesite": "strict"}
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def utc_text(moment):
    return moment.isoformat(timespec="seconds")


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def password_hash(password, salt_hex, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), iterations).hex()


def new_password_fields(password):
    # Yeni şifre için rastgele salt + hash
    salt = secrets.token_bytes(16).hex()
    return {"salt": salt, "iterations": PASSWORD_ITERATIONS, "hash": password_hash(password, salt, PASSWORD_ITERATIONS)}


def require_login(session: Optional[str] = Cookie(None)):
    # Panelin kullandığı adresler: geçerli oturum çerezi yoksa 401. Varsa hesabın id'si döner.
    if not session:
        raise HTTPException(401, "login_required")
    now = now_utc()
    with Session() as db, db.begin():
        row = db.get(LoginSession, token_hash(session))
        if row is None or datetime.fromisoformat(row.last_seen) < now - SESSION_IDLE:
            raise HTTPException(401, "login_required")
        if datetime.fromisoformat(row.last_seen) < now - SESSION_TOUCH:
            row.last_seen = utc_text(now)
        return row.account_id


def start_session(db, response, account_id):
    # Yeni oturum: anahtar tarayıcıya çerezle, hash'i veritabanına
    token = secrets.token_urlsafe(32)
    now = utc_text(now_utc())
    db.add(LoginSession(token_hash=token_hash(token), account_id=account_id, created_at=now, last_seen=now,
                        confirmed_at=now))
    response.set_cookie("session", token, **COOKIE)


# Şifre onayı: kritik işlemlerden önce (iş eklemek; işin kaynağını, hedefini ya da işlemini değiştirmek; yedekleri
# silmek; makine eklemek, kaldırmak) şifre son 10 dakikada girilmemişse 403 confirm_required. Panel şifreyi sorar
# (POST /account/confirm) ve isteği tekrarlar. Böylece açık unutulan bir tarayıcıdan ya da çalınan bir oturumla
# makinelerdeki dosyalar başka yere yedeklenemez, Taşı ile silinemez.
CONFIRM_WINDOW = timedelta(minutes=10)


def check_confirmed(session):
    with Session() as db:
        row = db.get(LoginSession, token_hash(session or ""))
    if row is None or not row.confirmed_at or datetime.fromisoformat(row.confirmed_at) < now_utc() - CONFIRM_WINDOW:
        raise HTTPException(403, "confirm_required")


def require_confirmed(session: Optional[str] = Cookie(None)):
    # require_login + şifre son 10 dakikada onaylanmış olmalı
    account_id = require_login(session)
    check_confirmed(session)
    return account_id


def device_text(user_agent, lang=None):
    # Tarayıcının kendini tanıttığı yazıdan (User-Agent) "Chrome · Windows" gibi kısa bir ad
    agent = user_agent or ""
    browser = next((name for key, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                           ("Chrome/", "Chrome"), ("Safari/", "Safari")) if key in agent), None)
    system = next((name for key, name in (("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iOS"),
                                          ("iPad", "iOS"), ("Mac OS", "macOS"), ("Linux", "Linux")) if key in agent), None)
    return " · ".join(part for part in (browser, system) if part) or text("auth.unknown_device", lang=lang)


def masked_email(email):
    # buket@balaban.com.tr -> b•••••@balaban.com.tr
    name, _, domain = (email or "").partition("@")
    return name[:1] + "•••••@" + domain


def code_hash(ticket, code):
    return hashlib.sha256((ticket + ":" + code).encode("utf-8")).hexdigest()


def issue_code(db, request, response, purpose, account_id, remember=False):
    # Yeni bilet + kod. Bu tarayıcının önceki bileti (varsa) silinir. Kodun kendisini döndürür (e-postaya yazılır).
    old = request.cookies.get("pending")
    if old:
        db.execute(delete(AuthCode).where(AuthCode.ticket_hash == token_hash(old)))
    ticket = secrets.token_urlsafe(32)
    code = "%06d" % secrets.randbelow(1_000_000)
    now = now_utc()
    db.add(AuthCode(ticket_hash=token_hash(ticket), account_id=account_id, purpose=purpose, code_hash=code_hash(ticket, code),
                    attempts=0, sent_at=utc_text(now), expires_at=utc_text(now + CODE_LIFETIME), remember=int(remember)))
    response.set_cookie("pending", ticket, max_age=PENDING_COOKIE_SECONDS, **COOKIE)
    return code


def pending_code(db, pending, purposes):
    # Bu tarayıcının bekleyen kodu (bilet çerezinden); yoksa ya da süresi dolduysa 400 code_expired
    row = db.get(AuthCode, token_hash(pending)) if pending else None
    if row is None or row.purpose not in purposes or datetime.fromisoformat(row.expires_at) <= now_utc():
        raise HTTPException(400, "code_expired")
    return row


def check_code(pending, purposes, code):
    # Kodu kontrol eder. Doğruysa kod silinir ve (purpose, account_id, remember) döner.
    # Yanlışsa deneme sayılır (code_wrong); 5 yanlıştan sonra kod geçersiz (code_too_many: yeni kod gerekir).
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    with Session() as db, db.begin():
        row = pending_code(db, pending, purposes)
        if row.attempts >= CODE_MAX_ATTEMPTS:
            raise HTTPException(400, "code_too_many")
        if not hmac.compare_digest(row.code_hash, code_hash(pending, code)):
            row.attempts += 1
            # 5. yanlışta hemen "çok fazla deneme": kod bundan sonra kullanılamaz, panel yeni kod isteyene kadar kilitlenir
            left = CODE_MAX_ATTEMPTS - row.attempts
        else:
            db.delete(row)
            left = None
        result = (row.purpose, row.account_id, bool(row.remember))
    if left is not None:   # deneme sayısı kaydedildikten sonra hata
        raise wrong("code_wrong", left) if left > 0 else HTTPException(400, "code_too_many")
    return result


def send_auth_email(email, kind, code, lang, params=None):
    # Kod e-postası bildirim sistemi üzerinden, kanal olmadan doğrudan adrese gider (sistemin e-posta hesabından).
    # kind: verify / login / reset; lang: hesabın dili. Bildirim sistemine ulaşılamazsa 503 email_unavailable.
    # Adres geçersizse ya da alan adı mail kabul etmiyorsa (bildirim sistemi kontrol eder) 400 signup_email_invalid.
    settings = notification_settings()
    if settings is None:
        raise HTTPException(503, "email_unavailable")
    values = dict(params or {}, code=code)
    title = text("auth.mail.%s.subject" % kind, values, lang)
    intro = text("auth.mail.%s.intro" % kind, values, lang)
    note = text("auth.mail.%s.note" % kind, values, lang)
    plain = "\n".join([intro, "", code[:3] + " " + code[3:], "", note, "", text("mail.footer", lang=lang)])
    e = html.escape
    body = (
        '<div style="background:#eef1f4;padding:24px 12px;font-family:Segoe UI,Arial,sans-serif">'
        '<div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #d6dce2;border-radius:10px;'
        'padding:24px;color:#16202a;font-size:15px;line-height:1.55">%s'
        '<div style="font-family:Consolas,monospace;font-size:32px;letter-spacing:8px;margin:16px 0">%s %s</div>'
        '<div style="font-size:13px;color:#5a6875">%s</div></div></div>'
        % (e(intro).replace("\n", "<br>"), code[:3], code[3:], e(note).replace("\n", "<br>")))
    message = {"owner": "backup-system", "to": {"type": "email", "address": email}, "title": title,
               "text": plain, "html": body}
    try:
        response = notification_request(settings, "POST", "/messages", json=message)
    except requests.RequestException:
        log.warning("Could not send the code e-mail: the notification system is unreachable")
        raise HTTPException(503, "email_unavailable")
    if response.status_code == 400 and notification_error(response) in ("invalid_address", "address_undeliverable"):
        raise HTTPException(400, "signup_email_invalid")   # e-posta servisi çalışıyor; adres yanlış
    if response.status_code != 202:
        log.warning("Could not send the code e-mail: %s %s", response.status_code, response.text[:200])
        raise HTTPException(503, "email_unavailable")


def notification_error(response):
    # Bildirim sisteminin hata kodu ({"detail": "invalid_address"}); okunamazsa None
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return None
    return detail if isinstance(detail, str) else None


def trusted_device(db, device, account_id):
    # Bu tarayıcı bu hesap için hatırlanıyor mu?
    if not device:
        return False
    row = db.get(TrustedDevice, token_hash(device))
    return row is not None and row.account_id == account_id and datetime.fromisoformat(row.expires_at) > now_utc()


def remember_device(db, request, response, account_id):
    token = secrets.token_urlsafe(32)
    now = now_utc()
    db.add(TrustedDevice(token_hash=token_hash(token), account_id=account_id, created_at=utc_text(now),
                         expires_at=utc_text(now + DEVICE_LIFETIME), device=device_text(request.headers.get("user-agent"))))
    response.set_cookie("device", token, max_age=int(DEVICE_LIFETIME.total_seconds()), **COOKIE)


def check_password(username, password):
    # accounts tablosundaki hash ile karşılaştır (şifrenin kendisi hiçbir yerde saklanmaz).
    # Doğruysa hesap, değilse None döner.
    with Session() as db:
        account = db.scalar(select(Account).where(Account.username == username))
    if account is None:
        # Kullanıcı adı yoksa da aynı hesaplama yapılır: cevap süresinden kullanıcı adının var olup olmadığı anlaşılmasın
        hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes(16), PASSWORD_ITERATIONS)
        return None
    digest = password_hash(password, account.salt, account.iterations)
    return account if hmac.compare_digest(digest, account.hash) else None


# ---------------- İki adımlı giriş (doğrulama uygulaması, TOTP) ----------------
# Hesapta açılırsa tanınmayan tarayıcıdan girişte e-posta kodu yerine telefondaki uygulamanın (Google / Microsoft
# Authenticator ...) 6 haneli kodu sorulur. E-posta hesabı ele geçirilse bile panele girilemez. Kod 30 saniyede bir
# değişir (RFC 6238); saat kayması için bir önceki ve bir sonraki kod da geçer, ama bir kod iki kez kullanılamaz.
# Telefon kaybolursa: açarken verilen 10 tek kullanımlık kurtarma kodundan biri; o da yoksa sunucuda reset_2fa.py.
TOTP_STEP = 30
TOTP_DIGITS = 6
TOTP_ISSUER = "BYKUP"
RECOVERY_COUNT = 10
TOTP_MAX_FAILS = 10                 # hesap başına 10 dakikada 10 yanlış kod -> 10 dakika denenemez
TOTP_FAILS = {}                     # hesap id'si -> yanlış kodların zamanları (hafızada)
TOTP_BLOCKED = {}                   # hesap id'si -> engelin biteceği zaman


def totp_code(secret, step):
    key = base64.b32decode(secret)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return "%0*d" % (TOTP_DIGITS, number % 10 ** TOTP_DIGITS)


def totp_match(secret, code, last_step=None):
    # Kod doğruysa zaman dilimini (step), değilse None döndürür. last_step ve öncesi kabul edilmez (tekrar kullanım).
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != TOTP_DIGITS:
        return None
    now = int(time.time()) // TOTP_STEP
    for step in (now, now - 1, now + 1):
        if (last_step is None or step > last_step) and hmac.compare_digest(totp_code(secret, step), code):
            return step
    return None


def recovery_hash(code):
    return hashlib.sha256(clean_code(code).encode("utf-8")).hexdigest()


def new_recovery_codes(account):
    # 10 yeni kurtarma kodu (XXXX-XXXX); hesapta sadece hash'leri durur, kodların kendisi bir kez gösterilir
    codes = ["".join(secrets.choice(CODE_ALPHABET) for _ in range(8)) for _ in range(RECOVERY_COUNT)]
    account.recovery_codes = json.dumps([recovery_hash(code) for code in codes])
    return [code[:4] + "-" + code[4:] for code in codes]


def check_second_factor(account, code):
    # Uygulamanın kodu ya da kullanılmamış bir kurtarma kodu doğru mu? Doğruysa hesabı günceller (kullanılan kod bir
    # daha geçmez) ve True döner. Yanlış kodlar hesap başına sayılır: 10 dakikada 10 yanlış -> 10 dakika 429.
    now = datetime.now()
    if TOTP_BLOCKED.get(account.id, now) > now:
        raise blocked(TOTP_BLOCKED[account.id], now)
    step = totp_match(cloud.unseal(account.totp_secret)["secret"], code, account.totp_last_step)
    if step is not None:
        account.totp_last_step = step
        TOTP_FAILS.pop(account.id, None)
        return True
    hashes = json.loads(account.recovery_codes or "[]")
    digest = recovery_hash(str(code or ""))
    if digest in hashes:
        hashes.remove(digest)
        account.recovery_codes = json.dumps(hashes)
        TOTP_FAILS.pop(account.id, None)
        return True
    fails = [t for t in TOTP_FAILS.get(account.id, []) if now - t < LOGIN_FAIL_WINDOW] + [now]
    if len(fails) >= TOTP_MAX_FAILS:
        TOTP_BLOCKED[account.id] = now + LOGIN_BLOCK
        TOTP_FAILS[account.id] = []
        raise blocked(TOTP_BLOCKED[account.id], now)
    TOTP_FAILS[account.id] = fails
    return False


def totp_qr(uri):
    # Uygulamanın okuyacağı QR kod (SVG, sayfaya data: adresiyle konur). segno yoksa None: panel anahtarı yazıyla gösterir
    try:
        import segno
    except ImportError:
        return None
    return segno.make(uri, error="m").svg_data_uri(scale=5, border=2, dark="#16202a")


# Deneme sınırları (hafızada; süreleri kısa olduğu için API yeniden başlayınca sıfırlanmaları sorun değil):
# - giriş: aynı IP'den aynı kullanıcı adına 10 dakikada 5 yanlış -> 10 dakika bekler
# - şifre değiştirmede mevcut şifre: hesaba göre aynı sınır
# - kayıt: aynı IP'den saatte en fazla 5 hesap
# - şifremi unuttum: aynı IP'den saatte en fazla 5 istek
LOGIN_MAX_FAILS = 5
LOGIN_FAIL_WINDOW = timedelta(minutes=10)
LOGIN_BLOCK = timedelta(minutes=10)
LOGIN_FAILS = {}       # (IP, kullanıcı adı) -> yanlış denemelerin zamanları
LOGIN_BLOCKED = {}     # (IP, kullanıcı adı) -> engelin biteceği zaman
PASSWORD_FAILS = {}    # hesap id'si -> yanlış mevcut şifre denemelerinin zamanları
PASSWORD_BLOCKED = {}  # hesap id'si -> engelin biteceği zaman
HOURLY_MAX = 5
HOURLY = {}            # ("signup" / "forgot", IP) -> zamanlar


def blocked(until, now, code="too_many_attempts"):
    # Engelli: 429 ve kaç saniye kaldığı (Retry-After başlığında; panel düğmeyi kilitleyip geri sayar)
    seconds = max(1, int((until - now).total_seconds() + 0.999))
    return HTTPException(429, code, headers={"Retry-After": str(seconds)})


def wrong(code, left, status=400):
    # Yanlış deneme: kalan deneme hakkı X-Attempts-Left başlığında (panel "kalan deneme: 3" yazar)
    return HTTPException(status, code, headers={"X-Attempts-Left": str(max(0, left))})


def hourly_limit(kind, request):
    # Saatte en fazla 5: aşıldıysa 429. Sayılması gerekiyorsa count() çağrılır.
    key = (kind, request.client.host if request.client else "")
    now = datetime.now()
    recent = [t for t in HOURLY.get(key, []) if now - t < timedelta(hours=1)]
    if len(recent) >= HOURLY_MAX:
        raise blocked(recent[0] + timedelta(hours=1), now)   # en eski deneme 1 saati doldurunca açılır
    return lambda: HOURLY.__setitem__(key, recent + [now])


@app.post("/login")
def login(request: Request, response: Response, body: dict = Body()):
    # Body {"username", "password"}. Cevap {"next"}:
    #   "done": giriş yapıldı (tarayıcı hatırlanıyor)
    #   "login_code": tanınmayan tarayıcı, e-postaya kod gitti ("email": gizlenmiş adres)
    #   "verify": e-posta henüz doğrulanmamış, doğrulama kodu gitti
    #   "totp": iki adımlı giriş açık, tanınmayan tarayıcı: doğrulama uygulamasının kodu (ya da kurtarma kodu) istenir
    username = body.get("username", "")
    key = (request.client.host if request.client else "", username)
    now = datetime.now()
    if LOGIN_BLOCKED.get(key, now) > now:
        raise blocked(LOGIN_BLOCKED[key], now)
    account = check_password(username, body.get("password", ""))
    if account is None:
        fails = [t for t in LOGIN_FAILS.get(key, []) if now - t < LOGIN_FAIL_WINDOW] + [now]
        if len(fails) >= LOGIN_MAX_FAILS:
            # 5. yanlış deneme: engel hemen başlar (panel geri saymaya bu cevapla başlar)
            LOGIN_BLOCKED[key] = now + LOGIN_BLOCK
            LOGIN_FAILS[key] = []
            audit("login_blocked", account_id_for(username), risky=True, actor=username[:64],
                  minutes=int(LOGIN_BLOCK.total_seconds() // 60))
            raise blocked(LOGIN_BLOCKED[key], now)
        LOGIN_FAILS[key] = fails
        audit("login_failed", account_id_for(username), actor=username[:64])
        raise wrong("wrong_credentials", LOGIN_MAX_FAILS - len(fails), 401)
    LOGIN_FAILS.pop(key, None)   # doğru şifre: o IP'nin o hesap için yanlış deneme sayacı sıfırlanır
    with Session() as db, db.begin():
        if not account.email_verified_at:
            code = issue_code(db, request, response, "verify", account.id)
            kind, step = "verify", "verify"
        elif trusted_device(db, request.cookies.get("device"), account.id):
            start_session(db, response, account.id)
            audit("login", account.id, db=db, method="trusted_device")
            return {"next": "done"}
        elif account.totp_secret:
            # İki adımlı giriş açık: e-posta gitmez, uygulamanın kodu sorulur (bilet aynı; kodu e-postada değil telefonda)
            issue_code(db, request, response, "totp", account.id)
            return {"next": "totp"}
        else:
            code = issue_code(db, request, response, "login", account.id)
            kind, step = "login", "login_code"
        send_auth_email(account.email, kind, code, account_language(db, account.id), login_mail_params(request, account))
    return {"next": step, "email": masked_email(account.email)}


def login_mail_params(request, account):
    # Giriş kodu e-postasındaki bilgiler: hesap, tarayıcı ve saat (hesabın dilinde)
    lang = language_or_default(account.language)
    return {"username": account.username, "device": device_text(request.headers.get("user-agent"), lang),
            "time": datetime.now().strftime(text("mail.date_format", lang=lang))}


@app.post("/signup")
def signup(request: Request, response: Response, body: dict = Body()):
    # Kayıt sayfası: Body {"company", "username", "email", "password"} -> hesap açılır (doğrulanmamış)
    # ve e-postaya doğrulama kodu gider. Kod girilince giriş yapılmış olur.
    count = hourly_limit("signup", request)
    values = {key: body.get(key) for key in ("company", "username", "email", "password")}
    if not all(isinstance(value, str) and value.strip() for value in values.values()):
        raise HTTPException(400, "signup_fields_required")
    company, username, email = (values[key].strip() for key in ("company", "username", "email"))
    if not EMAIL_PATTERN.match(email):
        raise HTTPException(400, "signup_email_invalid")
    if len(values["password"]) < PASSWORD_MIN_LENGTH:
        raise HTTPException(400, "new_password_too_short")
    remove_unverified()   # 24 saati geçen doğrulanmamış hesaplar: kullanıcı adları ve e-postaları boşa çıksın
    try:
        with Session() as db, db.begin():
            if db.scalar(select(Account.id).where(func.lower(Account.email) == email.lower())):
                raise HTTPException(409, "email_taken")
            account = Account(username=username, created_at=datetime.now().isoformat(timespec="seconds"),
                              company=company, email=email, **new_password_fields(values["password"]))
            db.add(account)
            db.flush()
            code = issue_code(db, request, response, "verify", account.id)
            audit("signup", account.id, db=db, company=company)
            send_auth_email(email, "verify", code, default_language())   # kayıt ekranı varsayılan dilde
    except IntegrityError:
        raise HTTPException(409, "username_taken")
    count()
    return {"next": "verify", "email": email}


@app.post("/auth/verify")
def verify_code(request: Request, response: Response, body: dict = Body(), pending: Optional[str] = Cookie(None)):
    # E-posta kodu: Body {"code"} (+ girişte {"remember": true}). Kayıt doğrulamasında ve yeni tarayıcıdan
    # girişte kullanılır. Doğruysa oturum açılır; girişte istenirse tarayıcı 30 gün hatırlanır.
    with Session() as db:
        row = pending_code(db, pending, ("verify", "login", "totp"))
        totp = row.purpose == "totp"
    if totp:
        purpose, account_id = "totp", check_totp_ticket(pending, body.get("code"))
    else:
        purpose, account_id, _ = check_code(pending, ("verify", "login"), body.get("code"))
    with Session() as db, db.begin():
        account = db.get(Account, account_id)
        if account is None:
            raise HTTPException(400, "code_expired")
        if purpose == "verify":
            account.email_verified_at = datetime.now().isoformat(timespec="seconds")
        elif body.get("remember"):
            remember_device(db, request, response, account_id)
        start_session(db, response, account_id)
        audit("email_verified" if purpose == "verify" else "login", account_id, db=db,
              method=None if purpose == "verify" else ("totp" if purpose == "totp" else "email_code"),
              remember=True if purpose != "verify" and body.get("remember") else None)
    response.delete_cookie("pending", **COOKIE)
    return {"ok": True, "verified": purpose == "verify"}


def check_totp_ticket(pending, code):
    # Girişteki uygulama kodu: bilet başına 5 yanlış (sonra tekrar giriş yapılmalı), hesap başına 10 dakikada 10 yanlış.
    # Doğruysa bilet silinir ve hesabın id'si döner.
    with Session() as db, db.begin():
        row = pending_code(db, pending, ("totp",))
        if row.attempts >= CODE_MAX_ATTEMPTS:
            raise HTTPException(400, "code_too_many")
        account = db.get(Account, row.account_id)
        if account is None or not account.totp_secret:
            raise HTTPException(400, "code_expired")
        if check_second_factor(account, code):
            db.delete(row)
            return account.id
        row.attempts += 1
        left = CODE_MAX_ATTEMPTS - row.attempts
    raise wrong("code_wrong", left) if left > 0 else HTTPException(400, "code_too_many")


def wait_for_resend(row):
    # Son koddan bu yana 60 saniye geçmediyse 429 resend_wait (kalan süreyle)
    now = now_utc()
    allowed = datetime.fromisoformat(row.sent_at) + timedelta(seconds=CODE_RESEND_AFTER)
    if now < allowed:
        raise blocked(allowed, now, "resend_wait")


@app.post("/auth/resend")
def resend_code(request: Request, pending: Optional[str] = Cookie(None)):
    # Bu tarayıcının bekleyen kodunu yeniden gönder (aynı bilet, yeni kod). En erken 60 saniyede bir.
    with Session() as db, db.begin():
        row = pending_code(db, pending, ("verify", "login", "reset"))
        wait_for_resend(row)
        code = "%06d" % secrets.randbelow(1_000_000)
        now = now_utc()
        row.code_hash, row.attempts = code_hash(pending, code), 0
        row.sent_at, row.expires_at = utc_text(now), utc_text(now + CODE_LIFETIME)
        account = db.get(Account, row.account_id) if row.account_id else None
        if account is not None:   # şifre sıfırlamada hesap yoksa kod gönderilmez, cevap yine aynı
            send_auth_email(account.email, row.purpose, code, account_language(db, account.id),
                            login_mail_params(request, account))
    return {"sent": True}


@app.post("/auth/change-email")
def change_email(request: Request, response: Response, body: dict = Body(), pending: Optional[str] = Cookie(None)):
    # Kayıt doğrulamasında "Adresi değiştir": Body {"email"} -> adres değişir, yeni adrese yeni kod gider
    email = str(body.get("email") or "").strip()
    if not EMAIL_PATTERN.match(email):
        raise HTTPException(400, "signup_email_invalid")
    with Session() as db, db.begin():
        row = pending_code(db, pending, ("verify",))
        wait_for_resend(row)   # adres değiştirmek de yeni kod göndermek: aynı 60 saniye kuralı
        account = db.get(Account, row.account_id)
        if db.scalar(select(Account.id).where(func.lower(Account.email) == email.lower(), Account.id != account.id)):
            raise HTTPException(409, "email_taken")
        account.email = email
        code = issue_code(db, request, response, "verify", account.id)
        send_auth_email(email, "verify", code, account_language(db, account.id))
    return {"next": "verify", "email": email}


@app.post("/auth/forgot")
def forgot_password(request: Request, response: Response, body: dict = Body()):
    # Şifremi unuttum: Body {"login"} (kullanıcı adı ya da e-posta). Hesap olsa da olmasa da aynı cevap:
    # böylece kimse hangi kullanıcı adlarının ya da e-postaların kayıtlı olduğunu öğrenemez.
    count = hourly_limit("forgot", request)
    login_text = str(body.get("login") or "").strip()
    if not login_text:
        raise HTTPException(400, "signup_fields_required")
    with Session() as db, db.begin():
        account = db.scalar(select(Account).where(or_(Account.username == login_text,
                                                      func.lower(Account.email) == login_text.lower())))
        if account is not None and not account.email_verified_at:
            account = None   # doğrulanmamış adrese sıfırlama kodu gönderilmez
        code = issue_code(db, request, response, "reset", account.id if account else None)
        if account is not None:
            send_auth_email(account.email, "reset", code, account_language(db, account.id))
    count()
    return {"next": "reset"}


@app.post("/auth/reset")
def reset_password(response: Response, body: dict = Body(), pending: Optional[str] = Cookie(None)):
    # Şifre sıfırlama: Body {"code", "password"}. Şifre değişir; bütün oturumlar kapanır ve hatırlanan
    # tarayıcılar unutulur. Giriş yapılmaz: yeni şifreyle giriş yapılır.
    password = body.get("password")
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LENGTH:
        raise HTTPException(400, "new_password_too_short")
    _, account_id, _ = check_code(pending, ("reset",), body.get("code"))
    if account_id is None:
        raise HTTPException(400, "code_wrong")   # hesap yoktu: kod da yoktu
    with Session() as db, db.begin():
        account = db.get(Account, account_id)
        for name, value in new_password_fields(password).items():
            setattr(account, name, value)
        db.execute(delete(LoginSession).where(LoginSession.account_id == account_id))
        db.execute(delete(TrustedDevice).where(TrustedDevice.account_id == account_id))
        audit("password_reset", account_id, risky=True, db=db)
    panel_recheck(account_id)   # açık paneller hemen kapanır
    response.delete_cookie("pending", **COOKIE)
    return {"changed": True}


@app.post("/logout")
def logout(response: Response, session: Optional[str] = Cookie(None)):
    if session:
        with Session() as db, db.begin():
            row = db.get(LoginSession, token_hash(session))
            account_id = row.account_id if row is not None else None
            db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(session)))
            if account_id is not None:
                audit("logout", account_id, db=db)
        panel_recheck(account_id)   # bu oturumun açık SSE bağlantıları hemen kapanır
    response.delete_cookie("session", **COOKIE)
    return {"ok": True}


@app.post("/account/logout-all")
def logout_all(response: Response, account_id: int = Depends(require_login)):
    # Hesap: bütün cihazlardan çıkış. Bu tarayıcı dahil bütün oturumlar kapanır, hatırlanan tarayıcılar unutulur.
    with Session() as db, db.begin():
        db.execute(delete(LoginSession).where(LoginSession.account_id == account_id))
        db.execute(delete(TrustedDevice).where(TrustedDevice.account_id == account_id))
        audit("logout_all", account_id, risky=True, db=db)
    panel_recheck(account_id)
    response.delete_cookie("session", **COOKIE)
    response.delete_cookie("device", **COOKIE)
    return {"ok": True}


@app.get("/me")
def me(session: Optional[str] = Cookie(None)):
    # Panel açılınca: giriş yapılmış mı, yapıldıysa panel hangi dilde açılsın (giriş yoksa varsayılan dil)
    try:
        account_id = require_login(session)
    except HTTPException:
        return {"logged_in": False, "language": default_language()}
    with Session() as db:
        return {"logged_in": True, "language": account_language(db, account_id)}


def remove_unverified():
    # 24 saat içinde e-postası doğrulanmayan hesaplar silinir (kodları da CASCADE ile)
    cutoff = (datetime.now() - UNVERIFIED_LIFETIME).isoformat(timespec="seconds")
    with Session() as db, db.begin():
        db.execute(delete(Account).where(Account.email_verified_at.is_(None), Account.created_at < cutoff))


def remove_expired():
    # Süresi dolan oturumlar, hatırlanan tarayıcılar ve kodlar (dakikada bir, ulaşılamıyor kontrolüyle birlikte)
    now = now_utc()
    with Session() as db, db.begin():
        db.execute(delete(LoginSession).where(LoginSession.last_seen < utc_text(now - SESSION_IDLE)))
        db.execute(delete(TrustedDevice).where(TrustedDevice.expires_at < utc_text(now)))
        db.execute(delete(AuthCode).where(AuthCode.expires_at < utc_text(now - timedelta(hours=1))))
    remove_unverified()


# ---------------- Makineler ----------------
# Makine eklemek: panelde makine başına bir kurulum kodu oluşturulur (24 saat, tek kullanımlık).
# Kurulum (Windows kurulum dosyası ya da Linux komutu) kodu önce kontrol eder (/machines/enroll/check),
# sonra servis ilk açılışta kodla kaydolur (/machines/enroll): makine o anda hesaba eklenir, kod silinir.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # karışan karakterler (0/O, 1/I) yok
ENROLL_LIFETIME = timedelta(hours=24)
ENROLL_MAX_FAILS = 10                        # aynı IP'den 10 dakikada 10 yanlış kod
ENROLL_FAIL_WINDOW = timedelta(minutes=10)
ENROLL_BLOCK = timedelta(minutes=10)         # -> 10 dakika kod denenemez
ENROLL_FAILS = {}                            # IP -> yanlış denemelerin zamanları (hafızada)
ENROLL_BLOCKED = {}                          # IP -> engelin biteceği zaman (hafızada)
# Kaldırma kodu belirli bir makinenin: IP sınırına ek olarak makine başına da sayılır (farklı IP'lerden aynı makineye
# deneme). Aynı sayılar: 10 dakikada 10 yanlış -> o makinenin kaldırma kodu 10 dakika denenemez.
REMOVAL_FAILS = {}                           # makine -> yanlış denemelerin zamanları (hafızada)
REMOVAL_BLOCKED = {}                         # makine -> engelin biteceği zaman (hafızada)


def now_utc():
    return datetime.now(timezone.utc)


def format_code(code):
    # "QH7K29XMB4TP" -> "QH7K-29XM-B4TP"
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def code_attempt_blocked(request):
    # Kurulum ve kaldırma kodlarında yanlış denemeler IP başına sayılır: çoksa 429 (10 dakika)
    ip = request.client.host if request.client else ""
    now = now_utc()
    if ENROLL_BLOCKED.get(ip, now) > now:
        raise blocked(ENROLL_BLOCKED[ip], now)
    return ip, now


def wrong_code(ip, now):
    fails = [t for t in ENROLL_FAILS.get(ip, []) if now - t < ENROLL_FAIL_WINDOW] + [now]
    if len(fails) >= ENROLL_MAX_FAILS:
        ENROLL_BLOCKED[ip] = now + ENROLL_BLOCK
        fails = []
    ENROLL_FAILS[ip] = fails
    raise HTTPException(400, "invalid_code")


def removal_attempt_blocked(machine_id, now):
    if REMOVAL_BLOCKED.get(machine_id, now) > now:
        raise blocked(REMOVAL_BLOCKED[machine_id], now)


def wrong_removal_code(ip, now, machine_id):
    fails = [t for t in REMOVAL_FAILS.get(machine_id, []) if now - t < ENROLL_FAIL_WINDOW] + [now]
    if len(fails) >= ENROLL_MAX_FAILS:
        REMOVAL_BLOCKED[machine_id] = now + ENROLL_BLOCK
        fails = []
    REMOVAL_FAILS[machine_id] = fails
    wrong_code(ip, now)   # IP başına da sayılır


def clean_code(code):
    return str(code or "").upper().replace("-", "").replace(" ", "")


def valid_enroll_code(db, request, code):
    # Kod geçerliyse kaydını döndürür; değilse 400 (yanlış denemeler IP başına sayılır, çoksa 429)
    ip, now = code_attempt_blocked(request)
    enroll = db.get(EnrollCode, clean_code(code))
    if enroll is None or datetime.fromisoformat(enroll.expires_at) <= now:
        wrong_code(ip, now)
    return enroll


@app.post("/machines/enroll/check")
def check_enroll_code(request: Request, body: dict = Body()):
    # Kurulum: Body {"code"} -> kod geçerli mi? (kodu harcamaz) Geçerliyse hesabın şirket adı döner
    with Session() as db:
        enroll = valid_enroll_code(db, request, body.get("code"))
        account = db.get(Account, enroll.account_id)
        return {"company": account.company or account.username}


@app.post("/machines/enroll")
def enroll_machine(request: Request, body: dict = Body()):
    # Servis ilk açılışta: Body {"code", "hostname"} -> makine kaydolur ve kodun hesabına eklenir.
    # Gizli anahtar sadece bu cevapta bir kere gönderilir; servis onu machine.json'a yazar.
    # Makinenin adı: kod oluşturulurken yazılan ad, yoksa bilgisayarın adı. Hesapta aynı ad varsa sonuna -2, -3 ...
    hostname = body.get("hostname")
    if not isinstance(hostname, str) or not hostname.strip():
        raise HTTPException(400, "name_required")
    machine_id = str(uuid.uuid4())
    secret = secrets.token_urlsafe(32)
    with Session() as db, db.begin():
        enroll = valid_enroll_code(db, request, body.get("code"))
        account_id = enroll.account_id
        taken = set(db.scalars(select(Machine.name).where(Machine.account_id == account_id)))
        base = (enroll.name or hostname).strip()
        name, number = base, 2
        while name in taken:
            name, number = "%s-%d" % (base, number), number + 1
        db.add(Machine(id=machine_id, secret_hash=hashlib.sha256(secret.encode("utf-8")).hexdigest(), name=name,
                       created_at=datetime.now().isoformat(timespec="seconds"), account_id=account_id))
        db.delete(enroll)
        audit("machine_added", account_id, actor="", db=db, machine=name)
        add_event_log(db, machine_id, account_id, "log.machine_added", {"name": name})
        add_event(db, account_id, machine_id, "machine_added")
    return {"id": machine_id, "secret": secret, "name": name}


@app.post("/enroll-codes", status_code=201)
def create_enroll_code(body: dict = Body(), account_id: int = Depends(require_confirmed)):
    # Panel: Body {"name"} (isteğe bağlı) -> yeni kurulum kodu
    name = body.get("name")
    name = name.strip() if isinstance(name, str) and name.strip() else None
    with Session() as db, db.begin():
        if name and db.scalar(select(Machine.id).where(Machine.account_id == account_id, Machine.name == name)):
            raise HTTPException(409, "duplicate_machine_name")
        db.execute(delete(EnrollCode).where(EnrollCode.expires_at <= now_utc().isoformat(timespec="seconds")))
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
            if db.get(EnrollCode, code) is None:
                break
        enroll = EnrollCode(code=code, account_id=account_id, name=name, created_at=now_utc().isoformat(timespec="seconds"),
                            expires_at=(now_utc() + ENROLL_LIFETIME).isoformat(timespec="seconds"))
        db.add(enroll)
        audit("enroll_code_created", account_id, db=db, machine=name)
    return enroll_dict(enroll)


def enroll_dict(enroll):
    return {"code": format_code(enroll.code), "name": enroll.name, "expires_at": enroll.expires_at}


@app.get("/enroll-codes")
def get_enroll_codes(account_id: int = Depends(require_login)):
    # Panel: bu hesabın henüz kullanılmamış, süresi dolmamış kodları (yeniden eskiye)
    with Session() as db:
        codes = db.scalars(select(EnrollCode).where(EnrollCode.account_id == account_id,
                                                    EnrollCode.expires_at > now_utc().isoformat(timespec="seconds"))
                           .order_by(EnrollCode.created_at.desc()))
        return [enroll_dict(enroll) for enroll in codes]


@app.delete("/enroll-codes/{code}")
def cancel_enroll_code(code: str, account_id: int = Depends(require_login)):
    # Panel: kullanılmamış kodu iptal et
    with Session() as db, db.begin():
        db.execute(delete(EnrollCode).where(EnrollCode.code == code.upper().replace("-", ""),
                                            EnrollCode.account_id == account_id))
    return {"cancelled": True}


def require_machine(x_machine_id: Optional[str] = Header(None), x_machine_secret: Optional[str] = Header(None)):
    # Servisin kullandığı adresler: makine id'si ve gizli anahtarı başlıklarda gelir.
    # Gizli anahtarın hash'i DB'dekiyle aynı değilse 401. Doğruysa makinenin id'si döner.
    if not x_machine_id or not x_machine_secret:
        raise HTTPException(401, "machine_credentials_required")
    with Session() as db:
        machine = db.get(Machine, x_machine_id)
    digest = hashlib.sha256(x_machine_secret.encode("utf-8")).hexdigest()
    if machine is None or not hmac.compare_digest(digest, machine.secret_hash):
        raise HTTPException(401, "wrong_machine_credentials")
    return x_machine_id


# --- Makinelere anlık haber: WebSocket ile "zil" ---
# Servis /machine/ws adresine bağlanır ve bağlantı açık kalır. Panelde makineyi ilgilendiren bir şey olunca (iş eklendi,
# düzenlendi, silindi; geri yükleme ya da silme istendi; kaynak klasör kontrolü başladı) API bu bağlantıdan sadece
# "ne oldu" bilgisini gönderir (zil). Ayrıntıyı servis yine bugünkü adreslerden alır (/jobs, /restore/pending,
# /machine/path-checks): kontroller tek yerde kalır. Bağlı olmayan makine (eski servis, WebSocket'i engelleyen ağ)
# eskisi gibi düzenli sorar; bağlı servis de kaçan bir haber olursa diye 5 dakikada bir sorar.
# Durum da bu bağlantıdan gelir: servis sadece değişince gönderir ({"type": "status", "data": ...}; yedek sürerken en
# fazla 5 saniyede bir), sunucu POST /status ile aynı şekilde işler (save_status). Boştaki makine durum göndermez:
# "son görülme" 30 saniyede bir gelen ping'le güncellenir, LIVE_WRITE_EVERY'de bir de son durumla tam yol çalışır
# (veritabanına yazılır, zamana bağlı sorunlar kontrol edilir: eskiden her 5 sn'lik durumla olduğu gibi).
# Bağlı olmayan servis durumu eskisi gibi POST /status ile gönderir. Loglar her zaman POST /logs ile gelir.
# Bekleyen bağlantılar thread tutmaz: async çalışır, event loop hepsini tek thread'de bekletir.
WS_IDLE_LIMIT = 90   # servis 30 saniyede bir "ping" gönderir; bu kadar saniye hiçbir şey gelmezse bağlantı ölü sayılır
ws_connections = {}  # makine id -> açık WebSocket (sadece event loop'un thread'i dokunur)
ws_loop = None       # API'nin event loop'u (lifespan'da alınır)


def ring(machine_id, kind):
    """Zil: makineye "kind" haberini gönder (jobs / restore / path_check). Her thread'den çağrılabilir; iş event loop'un
    sırasına konur (thread-safe). Makine bağlı değilse bir şey olmaz: servis kendi sorgusunda öğrenir.
    Veritabanı işlemi bittikten (commit) sonra çağrılmalı: servis hemen sorar, kayıt orada olmalı."""
    if ws_loop is None or machine_id is None:
        return
    asyncio.run_coroutine_threadsafe(ws_send(machine_id, {"type": kind}), ws_loop)


async def ws_send(machine_id, message):
    websocket = ws_connections.get(machine_id)
    if websocket is None:
        return
    try:
        await websocket.send_text(json.dumps(message))
    except Exception:
        pass   # bağlantı o an koptu: kendi döngüsü bitince tablodan çıkar


async def ws_save_status(websocket, status, machine_id):
    # WebSocket'ten gelen durum POST /status gibi işlenir (veritabanı thread'lerde çalışır). Makine kaldırılıyorsa
    # servise "remove" zili gider: servis durumu normal istekle gönderir, cevaptaki "remove" ile kendini kaldırır.
    try:
        answer = await run_in_threadpool(store_status, status, machine_id)
    except Exception:
        log.exception("Saving the status sent over WebSocket failed for machine %s", machine_id)
        return
    if answer.get("remove"):
        await websocket.send_text('{"type": "remove"}')


@app.websocket("/machine/ws")
async def machine_ws(websocket: WebSocket):
    # Kimlik bugünkü gibi başlıklarda gelir; yanlışsa bağlantı kabul edilmeden kapanır (tarayıcıya 403)
    machine_id = websocket.headers.get("x-machine-id")
    try:
        await run_in_threadpool(require_machine, machine_id, websocket.headers.get("x-machine-secret"))
    except HTTPException:
        await websocket.close(code=1008)   # 1008: kural ihlali
        return
    await websocket.accept()
    # Aynı makineden yeni bağlantı: yeni olan geçerli, eskisi kapanır (eski bağlantı ölmüş ama sunucu henüz fark
    # etmemiş olabilir; zil ona çalarsa haber kaybolur)
    old = ws_connections.get(machine_id)
    ws_connections[machine_id] = websocket
    if old is not None:
        try:
            await old.close(code=4000)   # 4000: aynı makineden yeni bağlantı geldi
        except Exception:
            pass
    await run_in_threadpool(online_check, machine_id)   # bağlandı: çevrimdışı görünüyorsa paneller hemen görsün
    try:
        while True:
            text = await asyncio.wait_for(websocket.receive_text(), WS_IDLE_LIMIT)
            if text == "ping":
                await websocket.send_text('{"type": "pong"}')
                status = seen_now(machine_id)
                if status is not None:
                    # 5 dakikadır tam yol çalışmadı: son durumla çalışır (veritabanı + zamana bağlı sorunlar)
                    await ws_save_status(websocket, status, machine_id)
                continue
            try:
                message = json.loads(text)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("type") == "status" and isinstance(message.get("data"), dict):
                await ws_save_status(websocket, message["data"], machine_id)
    except asyncio.TimeoutError:
        try:
            await websocket.close(code=1001)   # 1001: gidiyor (sessiz kaldı)
        except Exception:
            pass
    except (WebSocketDisconnect, RuntimeError):
        pass   # servis kapattı ya da bağlantı koptu
    finally:
        if ws_connections.get(machine_id) is websocket:
            del ws_connections[machine_id]
            await run_in_threadpool(online_check, machine_id)   # koptu: paneller hemen "çevrimdışı" görsün


# --- Panele anlık haber: SSE (Server-Sent Events) ---
# Panel /events adresini açık tutar (tek yönlü: sunucudan tarayıcıya). Hesabın panellerine giden haberler (zil: panel
# o zaman ilgili adresi sorar, veri yine oradan gelir):
#   status: bir makinenin durumu değişti (/status)
#   overview: genel bakışta bir şey değişti: sorun açıldı/kapandı, yeni olay, silinme sayısı (/overview)
#   logs: yeni log satırı (/logs, Loglar sayfası açıkken)
#   machines: makine eklendi, kaldırılıyor, kaldırıldı (/machines, /enroll-codes)
#   restore: bir geri yükleme / silme isteği bitti (/restore/requests/<id>)
#   path_check: bir kaynak klasör kontrolünün sonucu geldi (/path-checks/<id>)
#   version: panelin dosyaları değişti (sunucu güncellendi): "yeni sürüm var" şeridi. Bağlanınca da bir kez gider.
# Sekme görünmezken panel bağlantıyı kapatır. Bağlantı açıkken PANEL_KEEPALIVE'da bir boş satır gider (nginx sessiz
# bağlantıyı kesmesin). Oturum kontrolü: hesabın oturumları kapatılınca (çıkış, bütün cihazlardan çıkış, şifre
# değişti) hemen (panel_recheck); süresi dolan oturum için ayrıca PANEL_SESSION_CHECK'te bir. Oturum geçersizse akış biter.
# Ayrı çalışan izleyicinin (watcher.py) zilleri /internal/ring ile gelir (aşağıda).
PANEL_KEEPALIVE = 25
PANEL_SESSION_CHECK = 300
PANEL_KINDS = ("status", "overview", "logs", "machines", "restore", "path_check")
panel_listeners = {}   # hesap id -> {dinleyici id: {"queue", "waiting"}} (sadece event loop'un thread'i dokunur)

# Ayrı çalışan izleyici (watcher.py) panellerin listesine ulaşamaz (o liste API'nin belleğinde): zili API'ye sunucunun
# içinden /internal/ring ile iletir. Bu adres sadece 127.0.0.1'den ve ortak gizli anahtarla (internal.key: API'nin
# klasöründe, sadece backupapp okuyabilir, ilk ihtiyaçta oluşur) çağrılabilir; nginx onu dışarıya kapatır.
RING_REMOTE = False   # watcher.py True yapar
INTERNAL_URL = os.environ.get("BYKUP_INTERNAL_URL", "http://127.0.0.1:8001")
INTERNAL_KEY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "internal.key")
_internal_key = None


def internal_key():
    global _internal_key
    if _internal_key is None:
        try:
            fd = os.open(INTERNAL_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(32))
        except FileExistsError:
            pass   # öbür program oluşturmuş
        with open(INTERNAL_KEY_PATH) as f:
            _internal_key = f.read().strip()
    return _internal_key


def remote_ring(account_id, kind):
    session = requests.Session()
    session.trust_env = False   # sunucunun içi: ortamdaki proxy ayarları kullanılmaz
    try:
        session.post(INTERNAL_URL + "/internal/ring", json={"account_id": account_id, "kind": kind},
                     headers={"X-Internal-Key": internal_key()}, timeout=3)
    except requests.RequestException:
        pass   # API o an kapalı: panel 5 dakikalık sigortada görür


def notify_panel(account_id, kind, machine_id=None):
    """Zil: hesabın açık panellerine "kind" haberini gönder. Her thread'den çağrılabilir. machine_id: haber tek bir
    makineyle ilgiliyse (status): panel sadece o makineyi sorar."""
    if account_id is None:
        return
    if RING_REMOTE:
        threading.Thread(target=remote_ring, args=(account_id, kind), daemon=True).start()
        return
    if ws_loop is None:
        return
    ws_loop.call_soon_threadsafe(panel_put, account_id, kind, machine_id)


@app.post("/internal/ring")
def internal_ring(request: Request, body: dict = Body(), x_internal_key: Optional[str] = Header(None)):
    # İzleyiciden gelen zil. Dışarıdan gelen istek (nginx üzerinden) 127.0.0.1 görünmez (gerçek IP), anahtarı da bilmez.
    if (request.client is None or request.client.host != "127.0.0.1" or not x_internal_key
            or not hmac.compare_digest(x_internal_key, internal_key())):
        raise HTTPException(404, "not_found")
    if body.get("kind") not in PANEL_KINDS or not isinstance(body.get("account_id"), int):
        raise HTTPException(400, "ring_invalid")
    notify_panel(body["account_id"], body["kind"])
    return {"rung": True}


def panel_put(account_id, kind, machine_id=None):
    item = (kind, machine_id)
    for listener in panel_listeners.get(account_id, {}).values():
        if item not in listener["waiting"]:   # aynı haber zaten bekliyorsa bir kez yeter
            listener["waiting"].add(item)
            listener["queue"].put_nowait(item)


def panel_recheck(account_id):
    # Hesabın oturumları kapatıldı: hesabın açık SSE bağlantıları oturumlarını hemen yeniden kontrol eder
    if account_id is not None and ws_loop is not None and not RING_REMOTE:
        ws_loop.call_soon_threadsafe(panel_put, account_id, "recheck")


def panel_put_all(kind):
    # Bütün hesapların bütün açık panellerine (sürüm değişti)
    for account_id in list(panel_listeners):
        panel_put(account_id, kind)


@event.listens_for(Session, "after_commit")
def panel_after_commit(db):
    # İşlem içinde işaretlenen haberler (db.info["panel"]) kayıt bitince gönderilir: panel hemen sorar, veri hazır olmalı
    for account_id, kind in db.info.pop("panel", set()):
        notify_panel(account_id, kind)


@event.listens_for(Session, "after_rollback")
def panel_after_rollback(db):
    db.info.pop("panel", None)   # kayıt geri alındı: haber gitmez


def panel_mark(db, account_id, kind):
    # Bu işlem kaydedilince (commit) hesabın panellerine "kind" haberi gider
    if account_id is not None:
        db.info.setdefault("panel", set()).add((account_id, kind))


@app.get("/events")
async def panel_events(session: Optional[str] = Cookie(None)):
    account_id = await run_in_threadpool(require_login, session)   # giriş yoksa 401 (tarayıcı yeniden denemez)

    async def stream():
        listener = {"queue": asyncio.Queue(), "waiting": set()}
        listeners = panel_listeners.setdefault(account_id, {})
        listeners[id(listener)] = listener
        checked = time.monotonic()
        try:
            yield "retry: 5000\n\n"   # koparsa tarayıcı 5 saniye sonra yeniden bağlanır
            yield "event: version\ndata: " + json.dumps({"version": current_panel_version()}) + "\n\n"
            while True:
                try:
                    kind = await asyncio.wait_for(listener["queue"].get(), PANEL_KEEPALIVE)
                except asyncio.TimeoutError:
                    kind = None
                if kind is None or kind[0] == "recheck":
                    if kind is not None or time.monotonic() - checked >= PANEL_SESSION_CHECK:
                        if kind is not None:
                            listener["waiting"].discard(kind)
                        checked = time.monotonic()
                        try:
                            await run_in_threadpool(require_login, session)
                        except HTTPException:
                            return   # oturum kapandı: akış biter
                    if kind is None:
                        yield ": keepalive\n\n"
                    continue
                listener["waiting"].discard(kind)
                kind, machine_id = kind
                if kind == "version":
                    yield "event: version\ndata: " + json.dumps({"version": current_panel_version()}) + "\n\n"
                    continue
                yield "event: " + kind + "\ndata: " + json.dumps({"machine_id": machine_id} if machine_id else {}) + "\n\n"
        finally:
            listeners.pop(id(listener), None)
            if not listeners and panel_listeners.get(account_id) is listeners:
                del panel_listeners[account_id]

    # X-Accel-Buffering: nginx bu cevabı biriktirmeden hemen iletsin
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def add_event_log(db, machine_id, account_id, code, params):
    # Panelde yapılan makine işlemleri (eklendi / çıkarıldı) o makinenin loglarına yazılır (kod + değerler)
    panel_mark(db, account_id, "logs")
    db.add(Log(machine_id=machine_id, account_id=account_id, time=datetime.now().isoformat(timespec="milliseconds"),
               level="INFO", code=code, params=params))


@app.get("/machines")
def get_machines(account_id: int = Depends(require_login)):
    # Panel: bu hesabın makineleri (id, adı ve API'ye ilk kaydolduğu zaman)
    with Session() as db:
        # En yeni eklenen makine en üstte
        machines = db.scalars(select(Machine).where(Machine.account_id == account_id)
                              .order_by(Machine.created_at.desc(), Machine.name, Machine.id))
        # removal_requested_at: kaldırılıyor (servis kendini silene kadar); removal_warned_at: 24 saattir bekliyor
        return [{"id": m.id, "name": m.name, "created_at": m.created_at, "removal_requested_at": m.removal_requested_at,
                 "removal_warned_at": m.removal_warned_at} for m in machines]


def machine_name_or_400(body):
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(400, "name_required")
    return name.strip()


def own_machine(db, machine_id, account_id):
    # Makine bu hesabın değilse 404
    name = db.scalar(select(Machine.name).where(Machine.id == machine_id, Machine.account_id == account_id))
    if name is None:
        raise HTTPException(404, "machine_not_found")
    return name


@app.put("/machines/{machine_id}/name")
def rename_machine(machine_id: str, body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: makinenin adını değiştir (aynı hesapta aynı ad olamaz)
    name = machine_name_or_400(body)
    try:
        with Session() as db, db.begin():
            old = own_machine(db, machine_id, account_id)
            db.execute(update(Machine).where(Machine.id == machine_id).values(name=name))
            audit("machine_renamed", account_id, db=db, machine=old, name=name)
    except IntegrityError:
        raise HTTPException(409, "duplicate_machine_name")
    return {"id": machine_id, "name": name}


# ---------------- Makineyi kaldırma ----------------
# - Panelde çöp kutusu (DELETE /machines/<id>): makine "kaldırılıyor" olur (removal_requested_at). İşleri artık
#   servise gönderilmez. Servis bir sonraki haberinde (POST /status cevabında "remove") kendini makineden kaldırır,
#   silmeden önce /machine/removed ile haber verir: makine hesaptan çıkar (finish_removal). Makine kapalıysa açılınca.
# - Makinede elle kaldırılırsa (Windows: Uygulamalar; Linux: install.sh --uninstall) servis yine /machine/removed der.
# - 24 saatte kaldırılamazsa (makine açılmadı): sorun açılır, bildirim gider (makinenin işlerinin bildirim
#   kanallarına), panelde kırmızı (check_removals).
#   O zaman panelden "yine de kaldır" (DELETE /machines/<id>/forget) denebilir: makine hesaptan çıkar; servis
#   makinede kalmış olabilir, bir gün açılırsa yine kendini kaldırır.
REMOVAL_WARN_AFTER = timedelta(hours=24)
REMOVAL_CODE_LIFETIME = timedelta(hours=24)
# - Makinede elle kaldırmak için panelden kaldırma kodu alınır (POST /machines/<id>/removal-code). Kaldırıcı kodu
#   sunucuya sorar (/removal-codes/check; internet yoksa kaldırılamaz), servis "kaldırıldım" derken kodu da gönderir
#   (harcanır). Kodsuz kaldırılırsa (kaldırıcı atlatıldı) makine yine hesaptan çıkar ama "kodsuz kaldırıldı" bildirimi
#   gider. Servis zorla durdurulursa (kapanma ve güncelleme değil) /machine/stopped der: "servis durduruldu" sorunu.


@app.post("/machines/{machine_id}/removal-code", status_code=201)
def create_removal_code(machine_id: str, account_id: int = Depends(require_confirmed)):
    # Panel ("Removal code"): makinenin yeni kaldırma kodu; varsa eskisi silinir
    with Session() as db, db.begin():
        own_machine(db, machine_id, account_id)
        db.execute(delete(RemovalCode).where(or_(RemovalCode.machine_id == machine_id,
                                                 RemovalCode.expires_at <= now_utc().isoformat(timespec="seconds"))))
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
            if db.get(RemovalCode, code) is None and db.get(EnrollCode, code) is None:
                break
        removal = RemovalCode(code=code, machine_id=machine_id, created_at=now_utc().isoformat(timespec="seconds"),
                              expires_at=(now_utc() + REMOVAL_CODE_LIFETIME).isoformat(timespec="seconds"))
        db.add(removal)
        audit("removal_code_created", account_id, risky=True, db=db, machine=db.get(Machine, machine_id).name)
    return {"code": format_code(removal.code), "expires_at": removal.expires_at}


def valid_removal_code(db, machine_id, code):
    # Makinenin geçerli kaldırma kodu (yoksa None)
    removal = db.get(RemovalCode, clean_code(code))
    if removal is None or removal.machine_id != machine_id or datetime.fromisoformat(removal.expires_at) <= now_utc():
        return None
    return removal


@app.post("/removal-codes/check")
def check_removal_code(request: Request, body: dict = Body()):
    # Kaldırıcı: Body {"machine_id", "code"} -> kaldırmak için kod gerekiyor mu, verilen kod bu makinenin mi?
    # (kodu harcamaz; harcanması servis "kaldırıldım" deyince ya da /removal-codes/use). Makine hiçbir hesapta değilse
    # (zaten panelden çıkmış: zorla kaldırılmış, yine de panelden kaldırılmış ...) kod gerekmez: {"required": false}.
    # Kod boşsa 400 code_required (yanlış deneme sayılmaz); yanlış kodlar kurulum koduyla aynı sınırla sayılır.
    ip, now = code_attempt_blocked(request)
    machine_id = str(body.get("machine_id") or "")
    with Session() as db:
        machine = db.get(Machine, machine_id)
        if machine is None or machine.account_id is None:
            return {"required": False}
        if not clean_code(body.get("code")):
            raise HTTPException(400, "code_required")
        removal_attempt_blocked(machine_id, now)
        if valid_removal_code(db, machine_id, body.get("code")) is None:
            wrong_removal_code(ip, now, machine_id)
        return {"required": True, "name": machine.name}


@app.post("/removal-codes/use")
def use_removal_code(request: Request, body: dict = Body()):
    # Kaldırıcı, servis makinede yoksa (zorla silinmiş): Body {"machine_id", "code"} -> kod harcanır, makine hesaptan
    # çıkar (servis haber veremediği için kaldırıcı verir)
    ip, now = code_attempt_blocked(request)
    machine_id = str(body.get("machine_id") or "")
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        if machine is None or machine.account_id is None:
            return {"removed": True}
        removal_attempt_blocked(machine_id, now)
        removal = valid_removal_code(db, machine_id, body.get("code"))
        if removal is None:
            wrong_removal_code(ip, now, machine_id)
        db.delete(removal)
        finish_removal(db, machine, "uninstalled", "apps")   # bunu sadece Windows kaldırıcısı kullanır
    return {"removed": True}


@app.delete("/machines/{machine_id}")
def remove_machine(machine_id: str, account_id: int = Depends(require_confirmed)):
    # Panel (çöp kutusu): makine "kaldırılıyor" olur; servis kendini kaldırınca hesaptan çıkar
    with Session() as db, db.begin():
        name = own_machine(db, machine_id, account_id)
        machine = db.get(Machine, machine_id)
        if machine.removal_requested_at is None:
            machine.removal_requested_at = datetime.now().isoformat(timespec="seconds")
            audit("machine_removed", account_id, risky=True, db=db, machine=name)
            add_event_log(db, machine_id, account_id, "log.removal_requested", {"name": name})
            add_event(db, account_id, machine_id, "removal_requested")
            # Kaldırılan makinenin açık sorunları kapanır (artık yedek almayacak); "kaldırılamadı" sorunu ayrı açılır
            db.execute(delete(Problem).where(Problem.machine_id == machine_id))
    ring(machine_id, "remove")   # servis hemen durumunu (normal istekle) gönderir, cevaptaki "remove" ile kendini kaldırır
    return {"removal": "pending"}


@app.delete("/machines/{machine_id}/forget")
def forget_machine(machine_id: str, account_id: int = Depends(require_login)):
    # Panel ("yine de panelden kaldır"): sadece 24 saattir kaldırılamayan makinede. Makine hesaptan çıkar.
    with Session() as db, db.begin():
        own_machine(db, machine_id, account_id)
        machine = db.get(Machine, machine_id)
        if machine.removal_warned_at is None:
            raise HTTPException(409, "removal_not_stuck")
        audit("machine_forgotten", account_id, risky=True, db=db, machine=machine.name)
        finish_removal(db, machine, "forgotten")
    return {"removed": True}


@app.get("/removed-machines")
def get_removed_machines(account_id: int = Depends(require_login)):
    # Panel ("Removed machines"): bu hesaptan çıkmış makineler, en son kaldırılan en üstte.
    # how: removed / uninstalled / forced / forgotten (finish_removal)
    with Session() as db:
        machines = db.scalars(select(Machine).where(Machine.removed_account_id == account_id)
                              .order_by(Machine.removed_at.desc(), Machine.id))
        # delete_at: 45 gün sonra otomatik silineceği zaman (cleanup_removed); panel silme onayında gösterir
        return [{"id": m.id, "name": m.name, "removed_at": m.removed_at, "how": m.removed_how,
                 "delete_at": removed_delete_at(m)} for m in machines]


@app.delete("/removed-machines/{machine_id}")
def delete_removed_machine(machine_id: str, account_id: int = Depends(require_login)):
    # Panel (çarpı, onaydan sonra): makine 45 günü beklemeden tamamen silinir (purge_machine)
    with Session() as db, db.begin():
        machine = db.scalar(select(Machine).where(Machine.id == machine_id, Machine.removed_account_id == account_id))
        if machine is None:
            raise HTTPException(404, "machine_not_found")
        audit("machine_purged", account_id, risky=True, db=db, machine=machine.name)
        purge_machine(db, machine)
    return {"deleted": True}


@app.delete("/removed-machines")
def delete_all_removed_machines(account_id: int = Depends(require_login)):
    # Panel ("Delete all", onaydan sonra): listedeki bütün makineler tamamen silinir
    with Session() as db, db.begin():
        for machine in db.scalars(select(Machine).where(Machine.removed_account_id == account_id)).all():
            audit("machine_purged", account_id, risky=True, db=db, machine=machine.name)
            purge_machine(db, machine)
    return {"deleted": True}


@app.post("/machine/removed")
def machine_removed(body: dict = Body(default={}), machine_id: str = Depends(require_machine)):
    # Servis: kendini makineden kaldırıyor. Silmeden önce çağırır. Body {"code"}: elle kaldırmada kaldırma kodu.
    # Panelden istendiyse kod gerekmez; elle kaldırmada kod geçerliyse harcanır, değilse "kodsuz kaldırıldı".
    # Body {"via"}: kod nereden girildi (tray / apps / command; Removed machines listesinde görünür)
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        if machine.account_id is None:
            return {"removed": True}
        if machine.removal_requested_at:
            how = "removed"
        else:
            removal = valid_removal_code(db, machine_id, (body or {}).get("code"))
            how = "uninstalled" if removal is not None else "forced"
            if removal is not None:
                db.delete(removal)
        finish_removal(db, machine, how, (body or {}).get("via"))
    return {"removed": True}


@app.get("/machine/info")
def machine_info(machine_id: str = Depends(require_machine)):
    # Servis (tepsi ikonunun About penceresi): makinenin paneldeki adı, bağlı olduğu hesap, eklenme zamanı
    with Session() as db:
        machine = db.get(Machine, machine_id)
        account = db.get(Account, machine.account_id) if machine.account_id else None
        return {"name": machine.name, "account": (account.company or account.username) if account else None,
                "created_at": machine.created_at}


@app.post("/machine/stopped")
def machine_stopped(machine_id: str = Depends(require_machine)):
    # Servis: biri servisi durdurdu (bilgisayar kapanırken, güncellemede ve kaldırmada değil). Sorun açılır, bildirim
    # gider; servis tekrar durum gönderince kapanır (save_status).
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        if machine.account_id is not None and machine.removal_requested_at is None:
            if db.get(Problem, (machine_id, "stopped", 0)) is None:
                add_event_log(db, machine_id, machine.account_id, "log.service_stopped_manually", {"name": machine.name})
            open_problem(db, machine.account_id, machine_id, machine.name, "stopped", 0, "", [], {})
    return {"saved": True}


@app.post("/machine/shutdown")
def machine_shutdown(machine_id: str = Depends(require_machine)):
    # Servis: bilgisayar normal kapatılıyor ya da yeniden başlatılıyor. Panelde "offline" yerine "Shut down" yazar;
    # servis tekrar durum gönderince silinir (save_status). Kapalıyken zamanı gelen yedek için "ulaşılamıyor" sorunu
    # yine açılır (check_offline): yedek alınmadı.
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        if machine.account_id is not None and machine.removal_requested_at is None:
            machine.shutdown_at = datetime.now().isoformat(timespec="seconds")
            add_event_log(db, machine_id, machine.account_id, "log.machine_shutdown", {"name": machine.name})
    return {"saved": True}


@app.post("/machine/unexpected-stop")
def machine_unexpected_stop(body: dict = Body(default={}), machine_id: str = Depends(require_machine)):
    # Servis yeniden başladı ve önceki çalışmasının düzgün bitmediğini gördü. Body {"reason"}: crashed (bilgisayar
    # açıkken kapandı: zorla öldürüldü ya da çöktü; Windows / systemd yeniden başlattı) ya da power_loss (bilgisayar
    # düzgün kapanmadan yeniden açıldı: elektrik kesintisi, donma, zorla kapatma). Log, olay ve bildirim.
    reason = "power_loss" if (body or {}).get("reason") == "power_loss" else "crashed"
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        if machine.account_id is not None and machine.removal_requested_at is None:
            add_event_log(db, machine_id, machine.account_id, "log.unexpected_stop_" + reason, {"name": machine.name})
            add_event(db, machine.account_id, machine_id, "service_" + reason)
            notify(db, machine.account_id, machine_id, machine.name, "service_" + reason)
    return {"saved": True}


# Makinede kaldırma koduyla kaldırıldıysa nereden: tray (tepsi ikonu), apps (Windows Uygulamalar), command (Linux komutu)
REMOVAL_VIA = ("tray", "apps", "command")


def finish_removal(db, machine, how, via=None):
    # Makineyi hesaptan çıkar. how: removed (panelden kaldırıldı, servis kendini sildi) / uninstalled (makinede kaldırma
    # koduyla kaldırıldı) / forced (makinede kodsuz kaldırıldı) / forgotten (yine de panelden kaldırıldı; servis
    # makinede kalmış olabilir)
    # Makinenin işleri silinir, logları hesapta kalır. Makine kaydı silinmez ama hiçbir hesaba bağlı olmaz.
    account_id, name = machine.account_id, machine.name
    # Bildirim, makinenin işlerinin kanallarına gider: işler silinmeden önce
    notify(db, account_id, machine.id, name, "removed" if how in ("removed", "uninstalled") else "removed_" + how)
    db.execute(delete(Job).where(Job.machine_id == machine.id))
    db.execute(delete(JobArchive).where(JobArchive.machine_id == machine.id))   # servis yok: indirilemez, silinemez
    machine.account_id = None
    machine.removal_warned_at = None
    # Panelin "Removed machines" listesinde görünsün (hangi hesaptan, ne zaman, nasıl)
    machine.removed_account_id = account_id
    machine.removed_at = datetime.now().isoformat(timespec="seconds")
    machine.removed_how = via if how == "uninstalled" and via in REMOVAL_VIA else how
    machine.shutdown_at = None
    add_event_log(db, machine.id, account_id, "log.machine_" + how, {"name": name})
    add_event(db, account_id, machine.id, "machine_" + how)
    # Makinenin açık sorunları ve iş kayıtları sessizce silinir (hesapta değil artık)
    db.execute(delete(Problem).where(Problem.machine_id == machine.id))
    db.execute(delete(JobHealth).where(JobHealth.machine_id == machine.id))
    db.execute(delete(RemovalCode).where(RemovalCode.machine_id == machine.id))


def check_removals():
    # 24 saattir kaldırılamayan makine (açılmadı): sorun açılır (Genel bakış), bildirim gider, panelde kırmızı
    now = datetime.now()
    limit = (now - REMOVAL_WARN_AFTER).isoformat(timespec="seconds")
    with Session() as db, db.begin():
        stuck = db.scalars(select(Machine).where(Machine.account_id.is_not(None), Machine.removal_warned_at.is_(None),
                                                 Machine.removal_requested_at <= limit)).all()
        for machine in stuck:
            machine.removal_warned_at = now.isoformat(timespec="seconds")
            _, seen = current_status(db, machine.id)
            requested = datetime.fromisoformat(machine.removal_requested_at)
            details = [("mail.row.requested", {"date": requested}, False)]
            params = {"requested": machine.removal_requested_at}
            if seen is not None:
                details.append(("mail.row.last_seen", {"date": datetime.fromisoformat(seen)}, False))
                params["last_seen"] = seen
            open_problem(db, machine.account_id, machine.id, machine.name, "removal_stuck", 0, "", details, params)


@app.get("/targets")
def get_targets(account_id: int = Depends(require_login)):
    # Panel: iş formundaki hedef türü listesi. Bulut hesabı isteyen türlere (cloud_account) "available" eklenir:
    # şirketin sunucuda o türden hesabı var mı (yoksa türü formda çıkmaz)
    with Session() as db:
        mine = set(db.scalars(select(CloudAccount.kind).where(CloudAccount.account_id == account_id)))
    return {name: dict(info, available=name in mine) if info.get("cloud_account") else info
            for name, info in TARGET_TYPES.items()}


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
    if machine_id is not None:
        return machine_jobs(machine_id)
    with Session() as db:
        # Panel: kaldırılmakta olan makinelerin işleri gösterilmez
        removing = select(Machine.id).where(Machine.removal_requested_at.is_not(None))
        jobs = db.scalars(select(Job).where(Job.machine_id.in_(own_machines(account_id)), Job.machine_id.not_in(removing))
                          .order_by(Job.id)).all()
        # Panel: her işin bildirim kanalları da gider (servislere gitmez, onlar bildirimle ilgilenmez)
        channels = {}
        for link in db.scalars(select(JobChannel).where(JobChannel.job_id.in_([job.id for job in jobs]))):
            channels.setdefault(link.job_id, []).append(link.channel_id)
    return [dict(job_dict(job), channel_ids=channels.get(job.id, [])) for job in jobs]


def machine_jobs(machine_id):
    # Servisin işleri (GET /jobs ve /machine/sync)
    with Session() as db:
        if db.get(Machine, machine_id).removal_requested_at:
            return []   # kaldırılıyor: servis yedek almaz (işler bildirim kanalları için sunucuda kalır)
        jobs = db.scalars(select(Job).where(Job.machine_id == machine_id).order_by(Job.id)).all()
        # Şifreli işlerde sunucunun açık anahtarı da gider: servis her yedeğin şifresini bununla kilitler
        return [dict(job_dict(job), backup_key=backup_public_pem()) if job.encrypt else job_dict(job) for job in jobs]


# ---------------- Yedek şifreleme: sunucunun anahtarı ----------------
# Şifreli işlerde her yedeğin (tarih klasörünün) rastgele şifresi vardır. Servis şifreyi sunucunun açık anahtarıyla
# kilitleyip gönderir (/machine/backup-keys); kilidi sadece buradaki gizli anahtar (backup_key.pem) açar: geri yüklemede
# dosyayı açmak ve panelde şifreyi göstermek için. Gizli anahtar ilk gerektiğinde oluşur. KAYBOLURSA ŞİFRELİ YEDEKLER
# AÇILAMAZ: bir kopyası sunucu dışında güvenli bir yerde (USB bellek ...) saklanmalı. Repoya girmez (.gitignore).
BACKUP_KEY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backup_key.pem")
KEY_ID_PATTERN = re.compile(r"^[0-9a-f]{16}$")
_backup_key = None
_backup_key_lock = threading.Lock()
_passwords = {}          # yedek şifresinin numarası -> şifre (bir kez çözülür)
_derived = {}            # (şifre, salt) -> AES anahtarı


def backup_private_key():
    global _backup_key
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    with _backup_key_lock:
        if _backup_key is None:
            if not os.path.exists(BACKUP_KEY_PATH):
                key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
                pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption())
                descriptor = os.open(BACKUP_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # sadece sahibi
                with os.fdopen(descriptor, "wb") as f:
                    f.write(pem)
                log.warning("A new backup encryption key was created: %s. Keep a copy of it outside the server.",
                            BACKUP_KEY_PATH)
            with open(BACKUP_KEY_PATH, "rb") as f:
                _backup_key = serialization.load_pem_private_key(f.read(), password=None)
        return _backup_key


def backup_public_pem():
    from cryptography.hazmat.primitives import serialization
    return backup_private_key().public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")


def open_sealed(sealed):
    # Servisin kilitlediği şifreyi açar
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    return backup_private_key().decrypt(base64.b64decode(sealed), padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)).decode("utf-8")


def backup_password(key_id, account_id):
    # Arşivdeki numaranın şifresi; anahtar bu hesabın bir makinesine ait olmalı (yoksa ValueError)
    with Session() as db:
        row = db.scalar(select(BackupKey).where(BackupKey.id == key_id, BackupKey.machine_id.in_(own_machines(account_id))))
    if row is None:
        raise ValueError("backup key %s not found" % key_id)
    if key_id not in _passwords:
        _passwords[key_id] = open_sealed(row.sealed)
    return _passwords[key_id]


def sevenzip_key(password, salt):
    # 7-Zip'in anahtar türetmesi (servisle aynı): salt + şifre (UTF-16) + sayaç, 2^19 kez SHA-256
    cache = (password, salt)
    if cache not in _derived:
        sha = hashlib.sha256()
        block = salt + password.encode("utf-16-le")
        for counter in range(1 << 19):
            sha.update(block + counter.to_bytes(8, "little"))
        _derived[cache] = sha.digest()
    return _derived[cache]


@app.post("/machine/backup-keys")
def save_backup_key(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis: şifreli bir yedeğin kilitli şifresi {"id", "sealed", "folder", "target", "target_type"}. Aynı numara tekrar
    # gelirse (cevap kaybolmuş) bir şey değişmez.
    key_id, sealed = body.get("id"), body.get("sealed")
    fields = [body.get(name) for name in ("folder", "target", "target_type")]
    if (not isinstance(key_id, str) or not KEY_ID_PATTERN.match(key_id) or not isinstance(sealed, str)
            or not 0 < len(sealed) <= 2000 or not all(isinstance(v, str) and 0 < len(v) <= 1000 for v in fields)):
        raise HTTPException(400, "backup_key_invalid")
    with Session() as db, db.begin():
        row = db.get(BackupKey, key_id)
        if row is not None:
            if row.machine_id != machine_id:
                raise HTTPException(409, "backup_key_conflict")
            return {"saved": True}
        db.add(BackupKey(id=key_id, machine_id=machine_id, folder=fields[0], target=fields[1], target_type=fields[2],
                         sealed=sealed, created_at=utc_text(now_utc())))
    return {"saved": True}


def encrypted_folders(db, machine_id, target_type, target):
    # Bu hedefte şifreli yedeği olan tarih klasörleri
    return set(db.scalars(select(BackupKey.folder).where(BackupKey.machine_id == machine_id,
                                                         BackupKey.target_type == target_type, BackupKey.target == target)))


@app.post("/restore/password")
def show_backup_password(body: dict = Body(), account_id: int = Depends(require_confirmed)):
    # Panel (Geri yükle): Body {"job_id" ya da "archive_id", "folder"} -> o yedeğin şifre(ler)i: 7-Zip ile elle açmak
    # için. Şifre onayı ister. Bir yedekte birden fazla şifre olabilir (yeniden denemede yenisi oluşur).
    with Session() as db:
        if body.get("archive_id") is not None:
            owner = own_archive(db, body.get("archive_id"), account_id)
        else:
            owner = own_job(db, body.get("job_id"), account_id)
        rows = db.scalars(select(BackupKey).where(BackupKey.machine_id == owner.machine_id,
                                                  BackupKey.target_type == owner.target_type,
                                                  BackupKey.target == owner.target,
                                                  BackupKey.folder == str(body.get("folder"))).order_by(BackupKey.created_at)).all()
        if not rows:
            raise HTTPException(404, "backup_key_not_found")
        add_event(db, account_id, owner.machine_id, "backup_password", params={"folder": str(body.get("folder"))})
        audit("backup_password_shown", account_id, risky=True, db=db, job=audit_job(db, owner),
              folder=str(body.get("folder"))[:40])
        db.commit()
    return {"passwords": [open_sealed(row.sealed) for row in rows]}


@app.get("/machine/cloud-token/{kind}")
def get_cloud_token(kind: str, machine_id: str = Depends(require_machine)):
    # Servis: hedefi bulut hesabı isteyen bir tür (targets.json'da cloud_account) olan iş çalışacağı zaman makinenin şirketinin o türden hesabının erişimini
    # ister ve sadece hafızada tutar. Token'lar sunucuda şifreli (cloud.py); şirkete add_cloud.py ile eklenir.
    # 404 cloud_account_missing: şirketin bu türden hesabı yok; 409 cloud_token_invalid: token çalışmıyor
    # (iptal edilmiş ...), yeniden eklenmeli; 502 cloud_unreachable: buluta ulaşılamadı
    if kind not in cloud.cloud_kinds():
        raise HTTPException(404, "cloud_account_missing")
    # Bulut erişimi sadece bu türden (pCloud, Drive ...) işi olan, kaldırılmakta olmayan makineye verilir: ele geçirilen
    # bir makine, işi olmayan bir bulut hesabının erişimini alamasın. Her veriliş API'nin loguna yazılır.
    with Session() as db:
        machine = db.get(Machine, machine_id)
        has_job = db.scalar(select(Job.id).where(Job.machine_id == machine_id, Job.target_type == kind).limit(1))
        row = db.scalar(select(CloudAccount).where(CloudAccount.account_id == machine.account_id,
                                                   CloudAccount.kind == kind)) \
            if machine.account_id and has_job is not None and not machine.removal_requested_at else None
    if row is None:
        raise HTTPException(404, "cloud_account_missing")
    log.info("Cloud access (%s) given to machine %s (account %s)", kind, machine_id, machine.account_id)
    try:
        return cloud.machine_token(row)
    except cloud.CloudError as error:
        raise HTTPException(409 if error.code == "cloud.token_invalid" else 502,   # cloud.unreachable
                            "cloud_token_invalid" if error.code == "cloud.token_invalid" else "cloud_unreachable")


def own_machines(account_id):
    # Bu hesabın makinelerinin id'leri (sorgu içinde kullanılır: "makinesi bu hesabın olan ...")
    return select(Machine.id).where(Machine.account_id == account_id)


def job_dict(job):
    # İş -> panele ve servise giden biçim
    return {"id": job.id, "machine_id": job.machine_id, "source": job.source, "target_type": job.target_type,
            "target": job.target, "schedule": job.schedule, "mode": job.mode, "compression": job.compression,
            "backup_type": job.backup_type, "keep": job.keep, "recycle_free_gb": job.recycle_free_gb,
            "encrypt": bool(job.encrypt), "dated": job.dated != 0}


def same_path(a, b):
    # Aynı iş kontrolü için iki yol aynı mı: sondaki \ ya da / fark etmez; Windows yolunda (C:\...) büyük/küçük harf de
    # fark etmez (Linux'ta eder). Paneldeki samePath ile aynı kural.
    x, y = (a or "").strip().rstrip("\\/"), (b or "").strip().rstrip("\\/")
    if re.match(r"^[A-Za-z]:", x):
        return x.replace("/", "\\").lower() == y.replace("/", "\\").lower()
    return x == y


def path_overlaps(a, b):
    # İki klasör aynı mı ya da biri ötekinin içinde mi (same_path ile aynı kurallar; kaynak ve hedef için)
    def clean(p):
        p = (p or "").strip().rstrip("\\/")
        return (p.replace("/", "\\").lower(), "\\") if re.match(r"^[A-Za-z]:", p) else (p, "/")
    (x, sep), (y, _) = clean(a), clean(b)
    return x == y or x.startswith(y + sep) or y.startswith(x + sep)


JOB_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")   # "02:00"
JOB_OPTIONS = {"mode": ("copy", "move"), "compression": ("none", "zip", "7z"), "backup_type": ("full", "incremental")}
INTERVAL_MAX = 525600   # en fazla bir yıl (dakika)


def text_field(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 1000 and "\0" not in value


def check_job_fields(job):
    # İşin alanları (panel formu da aynılarına bakar; istek elle de gönderilebilir). Hatalı iş veritabanına girmez:
    # girerse servis onu çalıştıramaz ve sunucunun arka plan kontrolleri bozulur. Hata kodu panelde form.error_<...>
    if not isinstance(job, dict) or not isinstance(job.get("machine_id"), str):
        raise HTTPException(400, "job_machine")
    if not text_field(job.get("source")):
        raise HTTPException(400, "job_source")
    if not isinstance(job.get("target_type"), str) or job["target_type"] not in TARGET_TYPES:
        raise HTTPException(400, "job_target_type")
    if not text_field(job.get("target")):
        raise HTTPException(400, "job_target")
    schedule = job.get("schedule")
    kind = schedule.get("type") if isinstance(schedule, dict) else None
    if kind not in ("daily", "weekly", "interval"):
        raise HTTPException(400, "job_schedule")
    if kind == "interval":
        minutes = schedule.get("minutes")
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= INTERVAL_MAX:
            raise HTTPException(400, "job_minutes")
    elif not isinstance(schedule.get("time"), str) or not JOB_TIME.match(schedule["time"]):
        raise HTTPException(400, "job_time")
    if kind == "weekly":
        days = schedule.get("days")
        if (not isinstance(days, list) or not days or len(set(days)) != len(days)
                or not all(isinstance(d, str) and d in DAYS for d in days)):
            raise HTTPException(400, "job_days")
    for name, allowed in JOB_OPTIONS.items():
        if job.get(name, allowed[0]) not in allowed:
            raise HTTPException(400, "job_invalid_option")
    if not isinstance(job.get("encrypt", False), bool):
        raise HTTPException(400, "job_invalid_option")
    # Yerel hedef: kaynakla aynı klasör ya da kaynağın içi olamaz (yedekler tekrar tekrar yedeklenir)
    if TARGET_TYPES[job["target_type"]].get("local_path"):
        if same_path(job["source"], job["target"]):
            raise HTTPException(400, "job_same_folder")
        if inside(job["target"], job["source"]):
            raise HTTPException(400, "job_target_inside")


def inside(child, parent):
    # child, parent klasörünün içinde mi (same_path / path_overlaps ile aynı kurallar)
    def clean(p):
        p = (p or "").strip().rstrip("\\/")
        return (p.replace("/", "\\").lower(), "\\") if re.match(r"^[A-Za-z]:", p) else (p, "/")
    (c, sep), (q, _) = clean(child), clean(parent)
    return c.startswith(q + sep)


# Sistem klasörleri: servis root / SYSTEM olarak çalışır; işletim sisteminin ve programların klasörleri (ve bunları içine
# alan C:\, /, /var gibi klasörler) kaynak ya da yerel hedef olamaz: panel hesabı ele geçirilse bile bunlar başka
# yere yedeklenemesin, Taşı ile silinemesin. Servis de aynı kontrolü (makinenin gerçek klasörleriyle) yapar.
SYSTEM_FOLDERS_WINDOWS = ("windows", "program files", "program files (x86)", "programdata")
SYSTEM_FOLDERS_LINUX = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/boot", "/proc", "/sys",
                        "/dev", "/run", "/var/lib", "/var/run", "/var/spool", "/root", "/snap", "/opt/superbackup")


def system_path(path):
    # Yol bir sistem klasörü mü, içinde mi, ya da bir sistem klasörünü içine alıyor mu?
    path = (path or "").strip()
    match = re.match(r"^([A-Za-z]):[\\/]*(.*)$", path)
    if match:
        parts = [p for p in re.split(r"[\\/]+", match.group(2).lower()) if p not in ("", ".")]
        if ".." in parts:
            return True   # yolu kısaltan ".." ile sistem klasörüne çıkılmasın
        # C:\ (sistem diski) bütünüyle; herhangi bir diskteki Windows, Program Files, ProgramData
        return (not parts and match.group(1).upper() == "C") or bool(parts and parts[0] in SYSTEM_FOLDERS_WINDOWS)
    if path.startswith("/"):
        parts = [p for p in path.split("/") if p not in ("", ".")]
        if ".." in parts:
            return True
        p = "/" + "/".join(parts)
        return any(p == f or p.startswith(f + "/") or f.startswith(p.rstrip("/") + "/") for f in SYSTEM_FOLDERS_LINUX)
    return False


def check_job_body(db, job, account_id, job_id=None):
    # Panelden gelen iş: önce alanları (check_job_fields), sonra makinesi bu hesabın olmalı, aynı makinede aynı kaynak
    # ve hedefle başka iş olmamalı (servis işleri kaynak + hedefle tanır; ikisi birbirine karışır). job_id: düzenlenen iş
    check_job_fields(job)
    if system_path(job.get("source")):
        raise HTTPException(400, "job_source_system")
    if TARGET_TYPES.get(job["target_type"], {}).get("local_path") and system_path(job.get("target")):
        raise HTTPException(400, "job_target_system")
    if db.scalar(select(Machine.id).where(Machine.id == job.get("machine_id"), Machine.account_id == account_id)) is None:
        raise HTTPException(400, "job_machine_not_in_account")
    # 7z'yi servisin yeni sürümü yapar: eski servis 7z'li işi tanımaz, hiç çalıştırmaz. Servis yapabildiklerini
    # durumunda bildirir (compressions); bildirmeyen (eski) servisin makinesinde 7z seçilemez.
    if job.get("compression") == "7z":
        status = db.scalar(select(MachineStatus.status).where(MachineStatus.machine_id == job["machine_id"]))
        if not isinstance(status, dict) or "7z" not in (status.get("compressions") or []):
            raise HTTPException(400, "job_7z_unsupported")
    for other in db.scalars(select(Job).where(Job.machine_id == job["machine_id"], Job.target_type == job["target_type"])):
        if other.id != job_id and same_path(other.source, job.get("source")) and same_path(other.target, job.get("target")):
            raise HTTPException(409, "job_duplicate")
    # Taşı dosyaları kaynaktan siler: aynı kaynağı (ya da iç içe klasörü) kullanan başka iş o dosyaları göremez
    for other in db.scalars(select(Job).where(Job.machine_id == job["machine_id"])):
        if (other.id != job_id and "move" in (other.mode, job.get("mode", "copy"))
                and path_overlaps(other.source, job.get("source"))):
            raise HTTPException(409, "job_source_move_shared")
    # Aynı hedef klasörü (ya da iç içe klasörleri) iki iş kullanamaz: tarih klasörleri karışır, "son N yedek"
    # ayarları çakışır.
    # Bulut hedefi şirketin ortak hesabı: bütün makinelerin işlerine bakılır. Yerel hedef: sadece aynı makine.
    if TARGET_TYPES.get(job["target_type"], {}).get("cloud_account"):
        same_place = Job.machine_id.in_(own_machines(account_id))
    else:
        same_place = Job.machine_id == job["machine_id"]
    for other in db.scalars(select(Job).where(same_place, Job.target_type == job["target_type"])):
        if other.id != job_id and path_overlaps(other.target, job.get("target")):   # aynı ya da iç içe
            raise HTTPException(409, "job_target_in_use")
    # Bulut hesabı isteyen tür: şirketin sunucuda o türden hesabı olmalı
    if TARGET_TYPES.get(job["target_type"], {}).get("cloud_account") and db.scalar(
            select(CloudAccount.id).where(CloudAccount.account_id == account_id,
                                          CloudAccount.kind == job["target_type"])) is None:
        raise HTTPException(400, "job_cloud_account_missing")
    # Son kaç yedek: boş (hepsi) ya da 1-1000. Taşı'da dosyanın tek kopyası yedekte: hep hepsi saklanır
    keep = job.get("keep")
    if keep is not None and (not isinstance(keep, int) or isinstance(keep, bool) or not 1 <= keep <= KEEP_MAX):
        raise HTTPException(400, "job_keep_invalid")
    if keep is not None and job.get("mode", "copy") == "move":
        raise HTTPException(400, "job_keep_move")
    # Kaynak klasör: panelin yaptırdığı son kontrol "yok / erişilemiyor" dediyse kaydedilmez (kontrol yapılamadıysa geçer)
    bad = known_bad_source(job["machine_id"], job["source"])
    if bad:
        raise HTTPException(400, "job_source_" + bad)
    # Geri dönüşüm klasörü: boş (kapalı) ya da boş yer sınırı 1-100000 GB; sadece Taşı + yerel hedefte. Yeni servis yapar:
    # eski servis bu alanı tanımaz, taşınan dosyaları yine siler; o yüzden servisi bildirmeyen makinede açılamaz.
    recycle = job.get("recycle_free_gb")
    if recycle is not None:
        if not isinstance(recycle, int) or isinstance(recycle, bool) or not 1 <= recycle <= RECYCLE_GB_MAX:
            raise HTTPException(400, "job_recycle_invalid")
        if job.get("mode", "copy") != "move" or not TARGET_TYPES[job["target_type"]].get("local_path"):
            raise HTTPException(400, "job_recycle_move_local")
        status = db.scalar(select(MachineStatus.status).where(MachineStatus.machine_id == job["machine_id"]))
        if not isinstance(status, dict) or "recycle" not in (status.get("features") or []):
            raise HTTPException(400, "job_recycle_unsupported")
    # Şifreleme: sadece 7z'de (şifre 7z'nin içinde durur; zip'in sağlam şifresini Windows açamaz, düz dosyada şifrenin
    # yeri yok). Yeni servis yapar.
    if job.get("encrypt"):
        if job.get("compression", "none") != "7z":
            raise HTTPException(400, "job_encrypt_needs_7z")
        status = db.scalar(select(MachineStatus.status).where(MachineStatus.machine_id == job["machine_id"]))
        if not isinstance(status, dict) or "encrypt" not in (status.get("features") or []):
            raise HTTPException(400, "job_encrypt_unsupported")
    # Desteklenen en düşük servis sürümü (MIN_SERVICE_VERSION): altındaki makineye yeni iş eklenemez, başka makinedeki
    # iş oraya taşınamaz. Mevcut işler çalışmaya ve düzenlenmeye devam eder. Durumu hiç gelmemiş makinede bakılmaz.
    if MIN_SERVICE_VERSION:
        old = db.get(Job, job_id) if job_id is not None else None
        if old is None or old.machine_id != job["machine_id"]:
            status, _ = current_status(db, job["machine_id"])
            version = status.get("version") if isinstance(status, dict) else None
            if version is not None and version_older(version, MIN_SERVICE_VERSION):
                raise HTTPException(409, "job_service_too_old")
    # Tarihsiz yedek: yeni servis yapar. Hedefte eski bir tarihsiz işin yedekleri (arşiv) duruyorsa olmaz: düz adlı
    # dosyalar ikisinde aynı olabilir, yeni iş eskilerin üstüne yazardı (önce o yedekler silinmeli ya da başka hedef)
    if "dated" in job and not isinstance(job["dated"], bool):
        raise HTTPException(400, "job_dated_invalid")
    if job.get("dated") is False:
        status = db.scalar(select(MachineStatus.status).where(MachineStatus.machine_id == job["machine_id"]))
        if not isinstance(status, dict) or "flat" not in (status.get("features") or []):
            raise HTTPException(400, "job_flat_unsupported")
        for archive in db.scalars(select(JobArchive).where(JobArchive.machine_id == job["machine_id"],
                                                           JobArchive.target_type == job["target_type"])):
            if same_path(archive.target, job.get("target")) and archive_flat(archive):
                raise HTTPException(409, "job_flat_old_backups")


def own_job(db, job_id, account_id):
    # İş bu hesabın bir makinesine ait olmalı; işi döndürür
    job = db.scalar(select(Job).where(Job.id == job_id, Job.machine_id.in_(own_machines(account_id))))
    if job is None:
        raise HTTPException(404, "job_not_found")
    return job


def fill_job(job, body):
    # Panelden gelen değerleri işe yaz
    job.machine_id = body["machine_id"]
    job.source = body["source"]
    job.target_type = body["target_type"]
    job.target = body["target"]
    job.schedule = body["schedule"]
    job.mode = body.get("mode", "copy")
    job.compression = body.get("compression", "none")
    job.backup_type = body.get("backup_type", "full")
    job.keep = body.get("keep")
    job.recycle_free_gb = body.get("recycle_free_gb")
    job.encrypt = 1 if body.get("encrypt") else None
    job.dated = 0 if body.get("dated") is False else None   # tarihsiz yedek (yoksa bugünkü gibi tarih klasörü)


def check_channel_ids(account_id, channel_ids):
    # İşe ya da kurala seçilen kanallar bu hesabın olmalı (panel sadece kendi kanallarını gösterir ama istek elle de
    # gönderilebilir). Bu hesabın işlerinde/kurallarında zaten kayıtlı olanlar bilinir; yeni bir kanal varsa bildirim
    # sisteminden hesabın kanalları alınıp bakılır (ulaşılamazsa 503: kanal doğrulanamadığı için kaydedilmez).
    if (not isinstance(channel_ids, list) or len(channel_ids) > 100
            or not all(isinstance(c, str) and 0 < len(c) <= 200 for c in channel_ids)):
        raise HTTPException(400, "bad_channels")
    wanted = set(channel_ids)
    if not wanted:
        return
    with Session() as db:
        known = set(db.scalars(select(JobChannel.channel_id).join(Job, Job.id == JobChannel.job_id)
                               .where(Job.machine_id.in_(own_machines(account_id)))))
        for rule in db.scalars(select(NotificationRule).where(NotificationRule.account_id == account_id)):
            known.update(rule.channel_ids or [])
    if wanted <= known:
        return
    own = {c["id"] for c in notification_proxy("GET", "/channels", params={"owner": notification_owner(account_id)})}
    if not wanted <= own:
        raise HTTPException(400, "channel_not_found")


def write_job_channels(db, job_id, body):
    # İşin kanalları: eskiler silinir, gönderilenler yazılır
    db.execute(delete(JobChannel).where(JobChannel.job_id == job_id))
    for channel_id in set(body.get("channel_ids") or []):
        db.add(JobChannel(job_id=job_id, channel_id=channel_id))


@app.post("/jobs", status_code=201)
def add_job(body: dict = Body(), account_id: int = Depends(require_confirmed)):
    # Panel: yeni iş -> {"id"}
    check_channel_ids(account_id, body.get("channel_ids") or [])
    with Session() as db, db.begin():
        check_job_body(db, body, account_id)
        job = Job()
        fill_job(job, body)
        db.add(job)
        db.flush()   # işin numarası (id) veritabanından gelsin
        write_job_channels(db, job.id, body)
        audit("job_created", account_id, db=db, job=audit_job(db, job), mode=job.mode or "copy",
              encrypt=True if job.encrypt else None)
    ring(job.machine_id, "jobs")
    return {"id": job.id}


@app.put("/jobs/{job_id}")
def update_job(job_id: int, body: dict = Body(), account_id: int = Depends(require_login),
               session: Optional[str] = Cookie(None)):
    # Panel: işi düzenle. Numarası değişmez: açık sorunları, geçmişi ve kanalları işle birlikte kalır.
    # Makine, kaynak, hedef ya da işlem (Kopyala / Taşı) değişiyorsa şifre onayı gerekir; zamanlama gibi ayarlar için değil.
    check_channel_ids(account_id, body.get("channel_ids") or [])
    with Session() as db, db.begin():
        job = own_job(db, job_id, account_id)
        if (body.get("machine_id") != job.machine_id or not same_path(body.get("source"), job.source)
                or body.get("target_type") != job.target_type or not same_path(body.get("target"), job.target)
                or body.get("mode", "copy") != (job.mode or "copy") or (job.encrypt and not body.get("encrypt"))):
            check_confirmed(session)
        check_job_body(db, body, account_id, job_id)
        old_machine, old_source, old_target = job.machine_id, job.source, (job.target_type, job.target)
        old_dated, old_text, old_encrypt = job.dated != 0, audit_job(db, job), bool(job.encrypt)
        fill_job(job, body)
        new_text = audit_job(db, job)
        audit("job_updated", account_id, db=db, job=new_text, was=old_text if old_text != new_text else None,
              risky=old_encrypt and not job.encrypt, encrypt_off=True if old_encrypt and not job.encrypt else None)
        if job.machine_id != old_machine:
            # İş başka makineye taşındı: eski makinedeki sorunları, sağlık kaydı ve geçmişi silinir
            db.execute(delete(Problem).where(Problem.job_id == job_id))
            db.execute(delete(JobHealth).where(JobHealth.job_id == job_id))
            db.execute(delete(Run).where(Run.job_id == job_id))
        if ((job.machine_id, job.source, (job.target_type, job.target)) != (old_machine, old_source, old_target)
                or (job.dated != 0) != old_dated):
            # Kaynak, hedef ya da düzen (tarihli / tarihsiz) değişti: eski yedekler yerinde kalır, "(eski ayar)" olarak
            # ayrıca görünür (bir katalogdaki bütün yedekler aynı düzende)
            archive_catalog(db, account_id, job_id, old_machine, old_source, old_target[0], old_target[1], "changed",
                            flat=not old_dated)
        write_job_channels(db, job_id, body)
    ring(old_machine, "jobs")
    if job.machine_id != old_machine:
        ring(job.machine_id, "jobs")   # iş başka makineye taşındı: iki makinenin de işleri değişti
    return {"saved": True}


@app.delete("/jobs/{job_id}")
def delete_job(job_id: int, backups: str = "keep", account_id: int = Depends(require_login),
               session: Optional[str] = Cookie(None)):
    # Panel: işi sil. Kanal bağları, sağlık kaydı ve geçmişi CASCADE ile silinir; açık sorunları burada.
    # backups=keep: yedekler hedefte kalır, Geri yükle'de "(silinmiş iş)" olarak görünür.
    # backups=delete: yedekler de silinir (servis hedefteki tarih klasörlerini siler; makine kapalıysa açılınca).
    # Yedekleri silmek şifre onayı ister.
    if backups == "delete":
        check_confirmed(session)
    with Session() as db, db.begin():
        job = own_job(db, job_id, account_id)
        audit("job_deleted", account_id, risky=backups == "delete", db=db, job=audit_job(db, job),
              backups_deleted=True if backups == "delete" else None)
        archive = archive_catalog(db, account_id, job_id, job.machine_id, job.source, job.target_type, job.target,
                                  "deleted")
        if archive is not None and backups == "delete":
            request_archive_delete(db, archive)
        db.execute(delete(Problem).where(Problem.job_id == job_id))
        db.execute(delete(Job).where(Job.id == job_id))
        machine_id = job.machine_id
    ring(machine_id, "jobs")
    if archive is not None and backups == "delete":
        ring(machine_id, "restore")   # yedekleri silme isteği
    return {"deleted": True}


# Makinelerin son durumu bellekte (RAM) de durur. Boştaki makine 5 saniyede bir aynı durumu gönderir: her seferinde
# veritabanına yazmak ve sorun kontrolü yapmak gereksiz yük (yük testinde en pahalı istek buydu). Bu yüzden:
# - her durum bellekteki kaydın yerine geçer (panel, çevrimdışı kontrolü ve klasör kontrolü en yeni hâli buradan okur);
# - veritabanına yazma ve sorun kontrolü sadece durumun kalıcı kısmı değişince ya da LIVE_WRITE_EVERY saniyede bir yapılır.
# Kalıcı kısım: işlerin hâli, sonuçları, hataları, özellikler... Yedeğin ilerlemesi (pending, total, active) ve
# gönderim zamanı (updated) sayılmaz: bunlar her seferinde değişir ama bellekte zaten en yenisi var.
# API yeniden başlarsa bellek boşalır: makinelerin ilk durumu yine veritabanına yazılır, hiçbir şey kaybolmaz.
# Not: bellek tek işçiye (worker) göre; birden fazla işçi olursa bu kayıt ortak bir yere (Redis gibi) taşınmalı.
LIVE_WRITE_EVERY = 300
live_status = {}   # makine id -> {"status", "updated_at", "key" (kalıcı kısmın özeti), "written" (son yazma, monotonic)}
live_lock = threading.Lock()


# Çevrimiçi kararını API verir (panel kendisi hesaplamaz, yoksa boştaki makine için sık sık sorması gerekirdi):
# WebSocket'i açıksa çevrimiçi; bağlı değilse (eski servis, proxy) son HTTP durumu ONLINE_SECONDS'tan yeniyse.
# Değişince (bağlandı, koptu, HTTP haberi kesildi) panellere o makinenin "status" zili çalar.
ONLINE_SECONDS = 120
http_seen = {}      # makine id -> son HTTP durumunun zamanı (monotonic)
online_known = {}   # makine id -> panellere en son bildirilen çevrimiçi hâli


def is_online(machine_id):
    seen = http_seen.get(machine_id)
    return machine_id in ws_connections or (seen is not None and time.monotonic() - seen < ONLINE_SECONDS)


def online_check(machine_id):
    # Makinenin çevrimiçi hâli değiştiyse hesabın panellerine o makinenin "status" zili
    online = is_online(machine_id)
    with live_lock:
        changed = online_known.get(machine_id) != online
        online_known[machine_id] = online
    if changed:
        with Session() as db:
            machine = db.get(Machine, machine_id)
            account_id = machine.account_id if machine is not None else None
        notify_panel(account_id, "status", machine_id)


def check_online():
    # Dakikada bir (offline_loop): HTTP haberi kesilen makineler
    for machine_id in set(http_seen) | set(online_known):
        online_check(machine_id)


def without_time(status):
    # Durum, gönderim zamanı (updated) olmadan: aynıysa panelin göreceği bir şey değişmemiş demektir
    return {k: v for k, v in status.items() if k != "updated"} if isinstance(status, dict) else status


def status_key(status):
    # Durumun kalıcı kısmının özeti: iki durumun özeti aynıysa veritabanına yeniden yazmaya gerek yok
    jobs = [{k: v for k, v in job.items() if k not in ("pending", "total")} if isinstance(job, dict) else job
            for job in status.get("jobs") or []]
    rest = {k: v for k, v in status.items() if k not in ("updated", "active", "jobs")}
    return hashlib.sha256(json.dumps([rest, jobs], sort_keys=True, default=str).encode("utf-8")).hexdigest()


def load_live_status():
    # API başlarken veritabanındaki son durumlar belleğe yüklenir. Yüklenmeseydi yeniden başlatmadan sonraki ilk
    # saniyelerde bütün makinelerin durumu aynı anda veritabanına yazılmaya çalışırdı (yük testinde API tıkandı).
    # Son yazma zamanları rastgele dağıtılır: 5 dakikalık yazmalar da hepsi aynı anda gelmesin.
    with Session() as db:
        rows = db.scalars(select(MachineStatus)).all()
    now = time.monotonic()
    wall = datetime.now()
    with live_lock:
        for row in rows:
            try:   # API yeniden başladı: son haberi yeni olan makine hemen çevrimdışı görünmesin
                age = (wall - datetime.fromisoformat(row.updated_at)).total_seconds()
                if 0 <= age < ONLINE_SECONDS:
                    http_seen[row.machine_id] = now - age
                    online_known[row.machine_id] = True
            except (TypeError, ValueError):
                pass
            if isinstance(row.status, dict):
                live_status[row.machine_id] = {"status": row.status, "updated_at": row.updated_at,
                                               "key": status_key(row.status),
                                               "written": now - random.uniform(0, LIVE_WRITE_EVERY)}


def seen_now(machine_id):
    # WebSocket ping'i: makine şu an orada, bellekteki "son görülme" güncellenir. Bellekteki durum LIVE_WRITE_EVERY'dir
    # veritabanına yazılmadıysa o durum döner (çağıran tam yolu çalıştırır), yoksa None.
    with live_lock:
        entry = live_status.get(machine_id)
        if entry is None:
            return None   # durum henüz gelmedi (servis bağlanınca hemen gönderir)
        entry["updated_at"] = datetime.now().isoformat(timespec="seconds")
        return entry["status"] if time.monotonic() - entry["written"] >= LIVE_WRITE_EVERY else None


def current_status(db, machine_id):
    # Makinenin en yeni durumu ve zamanı: bellekte varsa oradan, yoksa veritabanından. (None, None): hiç durum yok
    with live_lock:
        entry = live_status.get(machine_id)
    if entry is not None:
        return entry["status"], entry["updated_at"]
    row = db.get(MachineStatus, machine_id)
    return (row.status, row.updated_at) if row is not None else (None, None)


@app.post("/status")
def save_status(status: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis durumunu HTTP ile gönderir (WebSocket'e bağlı değil ya da "remove" zili geldi)
    http_seen[machine_id] = time.monotonic()
    answer = store_status(status, machine_id)
    online_check(machine_id)
    return answer


def store_status(status, machine_id):
    # Durum (HTTP ya da WebSocket'ten); makinenin eski durumunun yerine yazılır.
    update_slot_done(machine_id, status)
    # Cevaptaki "remove": makine panelden kaldırıldı, servis kendini makineden kaldırmalı.
    now_text = datetime.now().isoformat(timespec="seconds")
    key = status_key(status)
    with live_lock:
        previous = live_status.get(machine_id)
    if previous is not None and previous["key"] == key and time.monotonic() - previous["written"] < LIVE_WRITE_EVERY:
        # Kalıcı kısım aynı: sadece okuma. Makine kapatılmış, durdurulmuş, ulaşılamıyor sayılmış ya da kaldırılıyorsa
        # yine tam yola gidilir (bunlar kapanmalı / servise "kendini kaldır" denmeli).
        with Session() as db:
            machine = db.get(Machine, machine_id)
            quick = (machine.shutdown_at is None and machine.removal_requested_at is None
                     and db.get(Problem, (machine_id, "stopped", 0)) is None
                     and db.get(Problem, (machine_id, "offline", 0)) is None)
        if quick:
            with live_lock:
                live_status[machine_id] = dict(previous, status=status, updated_at=now_text)
            if without_time(status) != without_time(previous["status"]):
                notify_panel(machine.account_id, "status", machine_id)   # ilerleme değişti: paneller o makineyi sorsun
            return {"saved": True, "remove": False}
    with Session() as db, db.begin():
        db.merge(MachineStatus(machine_id=machine_id, updated_at=now_text,
                               status=status))   # merge: satır varsa güncelle, yoksa ekle
        machine = db.get(Machine, machine_id)
        machine.shutdown_at = None   # bilgisayar yeniden açıldı
        remove = machine.removal_requested_at is not None
        if not remove:
            if machine.account_id is not None and db.get(Problem, (machine_id, "stopped", 0)) is not None:
                # Servis yeniden çalışıyor: "durduruldu" sorunu kapanır, loga da yazılır
                add_event_log(db, machine_id, machine.account_id, "log.service_running_again", {"name": machine.name})
                close_problem(db, machine.account_id, machine_id, machine.name, "stopped", 0, "", [])
                # Kaçan yedekler: servis şimdi hemen alır; "tekrar çalışıyor" bildirimi gitti, ayrıca bildirilmez
                for missed in db.scalars(select(Problem).where(Problem.machine_id == machine_id,
                                                               Problem.kind == "missed")).all():
                    job = db.get(Job, missed.job_id)
                    close_problem(db, machine.account_id, machine_id, machine.name, "missed", missed.job_id,
                                  job.source + " -> " + job.target if job else "", [], send=False)
            check_status(db, machine_id, status)   # sorun açıldı / düzeldi mi? (bildirim)
        account_id = machine.account_id
    with live_lock:   # veritabanına yazıldı: bellekteki kayıt da güncellenir
        live_status[machine_id] = {"status": status, "updated_at": now_text, "key": key, "written": time.monotonic()}
    notify_panel(account_id, "status", machine_id)
    return {"saved": True, "remove": remove}


@app.get("/status")
def get_status(machine_id: Optional[List[str]] = Query(None), account_id: int = Depends(require_login)):
    # Panel: bu hesabın makinelerinin son durumu
    # stopped: biri servisi makinede durdurdu ("servis durduruldu" sorunu açık)
    # shutdown_at: bilgisayar normal kapatıldı (boşsa kapatılmadı ya da tekrar açıldı)
    # status içinde servisin gönderdikleri: system (işletim sistemi), version (servisin sürümü), işler...
    with Session() as db:
        query = (select(MachineStatus, Machine.shutdown_at).join(Machine, Machine.id == MachineStatus.machine_id)
                 .where(Machine.account_id == account_id).order_by(MachineStatus.machine_id))
        if machine_id:
            query = query.where(Machine.id.in_(machine_id))   # zil bu makineler için: sadece onlar (hesabın değilse boş)
        rows = db.execute(query).all()
        stopped = set(db.scalars(select(Problem.machine_id).where(Problem.kind == "stopped",
                                                                   Problem.machine_id.in_([row.machine_id for row, _ in rows]))))
        with live_lock:
            fresh = {row.machine_id: live_status.get(row.machine_id) for row, _ in rows}
        return [{"machine_id": row.machine_id,
                 "updated_at": fresh[row.machine_id]["updated_at"] if fresh[row.machine_id] else row.updated_at,
                 "status": fresh[row.machine_id]["status"] if fresh[row.machine_id] else row.status,
                 "stopped": row.machine_id in stopped, "shutdown_at": shutdown_at,
                 "online": is_online(row.machine_id),
                 "update_failed": update_failures.get(row.machine_id), **update_progress(row.machine_id)}
                for row, shutdown_at in rows]


@app.post("/logs")
def save_logs(entries: list = Body(), machine_id: str = Depends(require_machine)):
    # Servisin yeni log satırlarını kaydet, 30 günden eskileri sil
    cutoff = (datetime.now() - timedelta(days=LOG_RETENTION_DAYS)).isoformat(timespec="milliseconds")
    # Log, makinenin o an bağlı olduğu hesaba yazılır (bağlı değilse boş; eşleşince hesaba geçer)
    with Session() as db, db.begin():
        account_id = db.get(Machine, machine_id).account_id
        db.execute(delete(Run).where(Run.finished < cutoff))
        db.execute(delete(Event).where(Event.time < cutoff))
        for entry in entries:
            db.add(Log(machine_id=machine_id, account_id=account_id, time=entry.get("time"), level=entry.get("level"),
                       message=translate_os_error(entry.get("message")), error=entry.get("error"),
                       code=entry.get("code"), params=entry.get("params")))
        db.execute(delete(Log).where(Log.time < cutoff))
        if entries:
            panel_mark(db, account_id, "logs")   # Loglar sayfası açık panel yeni satırları hemen göstersin
    return {"saved": len(entries)}


LOGS_LIMIT = 500   # Loglar sayfasında bir seferde en fazla bu kadar satır


@app.get("/logs")
def get_logs(machine_id: Optional[str] = None, level: Optional[str] = None, since: Optional[str] = None,
             q: Optional[str] = None, limit: int = LOGS_LIMIT, after_id: Optional[int] = None,
             account_id: int = Depends(require_login)):
    # Panel: bu hesabın en yeni log satırları; makineye, seviyeye, başlangıç zamanına (since, "YYYY-AA-GG...")
    # ve aramaya (q: satırın değerlerinde ya da eski biçimdeki mesajında geçen yazı) göre filtrelenebilir.
    # Makinenin adı da gelir: hesaptan çıkarılmış makinenin eski logları da adıyla görünsün.
    query = (select(Log, Machine.name).outerjoin(Machine, Machine.id == Log.machine_id)
             .where(Log.account_id == account_id))
    if machine_id:
        query = query.where(Log.machine_id == machine_id)
    if level:
        query = query.where(Log.level == level)
    if since:
        query = query.where(Log.time >= since)
    if after_id is not None:
        query = query.where(Log.id > after_id)   # panel açıkken: sadece gösterilenlerden sonra gelenler
    if q:
        # Değerler (dosya yolları, makine adları...) params'ta JSON olarak duruyor; JSON'da \ iki kez yazılır
        query = query.where(or_(cast(Log.params, Text).like("%" + q.replace("\\", "\\\\") + "%"),
                                Log.message.like("%" + q + "%"), Log.code.like("%" + q + "%")))
    limit = max(1, min(limit, LOGS_LIMIT))   # elle büyük bir sayı istenirse de en fazla LOGS_LIMIT satır
    query = query.order_by(Log.time.desc(), Log.id.desc()).limit(limit)
    with Session() as db:
        rows = db.execute(query).all()
    return [{"id": entry.id, "machine_id": entry.machine_id, "machine_name": name, "time": entry.time, "level": entry.level,
             "message": entry.message, "error": entry.error, "code": entry.code, "params": entry.params or {}}
            for entry, name in rows]


# ---------------- Geri yükleme ----------------
# Hedef türü ne olursa olsun aynı akış: istek tabloya yazılır, servis 5 saniyede bir sorar,
# listeyi/dosyayı hedeften alıp API'ye gönderir. API hedef türlerini bilmez, bulut token'ı tutmaz.

def restore_path_ok(path):
    # Geri yüklenecek dosya hedefteki bir tarih klasörünün içinde olmalı: "2026-12-07_02-00-00/a/b.txt".
    # ".." ya da tam yol (C:\..., /etc/...) olamaz: servis makinede yönetici yetkisiyle çalışır, hedefin dışındaki
    # bir dosyayı okuyup sunucuya göndermesin.
    if not isinstance(path, str) or "\\" in path or "\0" in path:
        return False
    parts = path.split("/")
    return (len(parts) >= 2 and BACKUP_FOLDER.match(parts[0]) is not None
            and all(part not in ("", ".", "..") for part in parts))


def create_restore(job_id, kind, account_id, path=None):
    # İsteği kaydeder; servis alıp yerine getirene kadar "pending" kalır.
    # İş bu hesabın bir makinesine ait olmalı; isteğe işin o anki makinesi, yolları ve hedef türü yazılır.
    with Session() as db, db.begin():
        job = db.scalar(select(Job).where(Job.id == job_id, Job.machine_id.in_(own_machines(account_id))))
        if job is None:
            raise HTTPException(404, "job_not_found")
        request = RestoreRequest(machine_id=job.machine_id, source=job.source, target=job.target,
                                 target_type=job.target_type, kind=kind, path=path, status="pending",
                                 created_at=datetime.now().isoformat(timespec="seconds"))
        db.add(request)
        db.flush()   # isteğin numarası (id) veritabanından gelsin
    ring(request.machine_id, "restore")
    return {"id": request.id}


def get_restore(request_id):
    with Session() as db:
        r = db.get(RestoreRequest, request_id)
    if r is None:
        raise HTTPException(404, "restore_request_not_found")
    result = {"id": r.id, "machine_id": r.machine_id, "target": r.target, "target_type": r.target_type,
              "kind": r.kind, "path": r.path, "status": r.status, "files": r.files, "error": r.error}
    try:
        result["error"] = json.loads(r.error) if r.error else None
    except ValueError:
        pass   # eski biçim: düz yazı
    return result


def set_restore(request_id, status, files=None, error=None):
    with Session() as db, db.begin():
        db.execute(update(RestoreRequest).where(RestoreRequest.id == request_id)
                   .values(status=status, files=files, error=error))
        account_id = db.scalar(select(Machine.account_id).join(RestoreRequest, RestoreRequest.machine_id == Machine.id)
                               .where(RestoreRequest.id == request_id))
        panel_mark(db, account_id, "restore")   # bekleyen panel sonucu hemen alsın


# Panel
def account_restore(request_id, account_id):
    # Panel sadece kendi hesabının makinelerine ait isteği görebilir
    r = get_restore(request_id)
    with Session() as db:
        own = db.scalar(select(Machine.id).where(Machine.id == r["machine_id"], Machine.account_id == account_id))
    if own is None:
        raise HTTPException(404, "restore_request_not_found")
    return r


# ---------------- Katalog ("o tarihteki hali") ----------------
BACKUP_FOLDER = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$")   # servisin tarih klasörü: 2026-12-07_02-00-00


KEEP_MAX = 1000   # "son kaç yedek saklansın" en fazla
RECYCLE_GB_MAX = 100000   # geri dönüşüm klasörünün boş yer sınırı en fazla (GB)


def catalog_state(db, job_id, run_id):
    """Kaynağın o yedekteki hali: o yedeğe kadarki kayıtlar sırayla uygulanır -> {yol: [klasör, zip'li mi, boyut, zaman]}"""
    files = {}
    for changed, deleted in db.execute(select(CatalogRun.changed, CatalogRun.deleted)
                                       .where(CatalogRun.job_id == job_id, CatalogRun.id <= run_id)
                                       .order_by(CatalogRun.id)):
        for path in deleted or []:
            files.pop(path, None)
        files.update(changed or {})
    return files


def copy_path(folder, path, zipped):
    # Dosyanın hedefteki kopyasının yolu: "2026-12-07_02-00-00/alt/a.txt" (sıkıştırılmışsa .zip / .7z).
    # zipped (servisin kaydı): True = zip, "7z" = 7z, False = olduğu gibi
    return folder + "/" + path + (".7z" if zipped == "7z" else ".zip" if zipped else "")


def copy_compression(copy, folder, path):
    # Panelden gelen kopya yolu dosyanın kendi kopyası mı: False (olduğu gibi), "zip", "7z"; değilse None
    base = folder + "/" + path
    return {base: False, base + ".zip": "zip", base + ".7z": "7z"}.get(copy)


def retention_plan(db, job):
    """Son N yedek: fazlaysa en eski yedeğin silinme planı. Saklanan en eski yedeğin (next) halinde olup kopyası
    silinecek klasörde (oldest) duran dosyalar önce next'in klasörüne taşınır; böylece kalan yedekler eksiksiz kalır.
    Full'da liste boş çıkar (next'te zaten hepsi var). Gerek yoksa None."""
    if not job.keep or job.mode == "move":
        return None
    runs = db.scalars(select(CatalogRun).where(CatalogRun.job_id == job.id).order_by(CatalogRun.id).limit(2)).all()
    count = db.scalar(select(func.count()).select_from(CatalogRun).where(CatalogRun.job_id == job.id))
    if count <= job.keep or len(runs) < 2:
        return None
    oldest, following = runs
    if job_is_flat(job):
        return flat_retention_plan(db, job, oldest, following)
    expect_deletion(db, job.machine_id, job.target_type, job.target, [oldest.folder])
    move = [[copy_path(oldest.folder, path, zipped), copy_path(following.folder, path, zipped)]
            for path, (folder, zipped, _, _) in sorted(catalog_state(db, job.id, following.id).items())
            if folder == oldest.folder]
    return {"job_id": job.id, "oldest": oldest.folder, "next": following.folder, "move": move}


# ---- Tarihsiz yedek (işte dated = 0) ----
# Yedekler tarih klasörüne değil doğrudan hedefe yazılır: dosyanın en son yazılan hali kaynaktaki adıyla durur
# ("alt/list.bak"), eski halleri adına yazıldıkları yedeğin tarihini alır ("alt/list~2026-12-27_02-00-00.bak").
# Katalog ve panel her sürümü yine "<tarih>/<yol>" (copy) diye bilir; hedefteki gerçek ad burada hesaplanır: bir yolun
# en son yazılan kopyası (katalogda en son kaydın klasörü) düz addadır, diğerleri tarihli adda.
VERSION_MARK = "~"
KEY_FILE_PREFIX = ".bykup-key-"   # şifreli yedeğin kilitli şifre dosyası (tarihsiz işte: .bykup-key-<tarih>-<numara>)


def job_is_flat(job):
    return job is not None and job.dated == 0


def archive_flat(archive):
    return any(run.get("flat") for run in archive.runs or [])


def versioned_name(path, folder):
    # "alt/list.bak" + 2026-12-27_02-00-00 -> "alt/list~2026-12-27_02-00-00.bak" (uzantıdan önce)
    head, _, name = path.rpartition("/")
    base, ext = os.path.splitext(name)
    return (head + "/" if head else "") + base + VERSION_MARK + folder + ext


def latest_folders(changed_list):
    # Her yolun en son yazılan kopyasının klasörü (kayıtlar sırayla: sonraki öncekinin üstüne yazar)
    latest = {}
    for changed in changed_list:
        for path, value in (changed or {}).items():
            latest[path] = value[0]
    return latest


def flat_copy(path, folder, zipped, latest):
    # Tarihsiz işte o kopyanın hedefteki gerçek adı (sıkıştırma ekiyle)
    suffix = ".7z" if zipped == "7z" else ".zip" if zipped else ""
    return (path if latest.get(path) == folder else versioned_name(path, folder)) + suffix


def physical_copy(db, owner, copy, path, folder, zipped):
    # Panelin verdiği kopya ("<tarih>/<yol>") hedefte nerede: tarihli işte aynısı, tarihsiz işte gerçek adı.
    # owner: iş (Job) ya da arşiv (JobArchive)
    if isinstance(owner, JobArchive):
        if not archive_flat(owner):
            return copy
        latest = latest_folders(run.get("changed") for run in owner.runs or [])
    else:
        if not job_is_flat(owner):
            return copy
        latest = latest_folders(db.scalars(select(CatalogRun.changed).where(CatalogRun.job_id == owner.id)
                                           .order_by(CatalogRun.id)))
    return flat_copy(path, folder, zipped, latest)


def request_physical_path(db, r):
    # Geri yükleme isteğindeki kopya ("<tarih>/<yol>") hedefte nerede: işin (yoksa arşivin) kataloğundan bulunur
    owner = db.scalar(select(Job).where(Job.machine_id == r.machine_id, Job.target_type == r.target_type,
                                        Job.target == r.target, Job.source == r.source))
    owners = [owner] if owner is not None else []
    owners += db.scalars(select(JobArchive).where(JobArchive.machine_id == r.machine_id,
                                                  JobArchive.target_type == r.target_type, JobArchive.target == r.target,
                                                  JobArchive.source == r.source)).all()
    folder = (r.path or "").split("/")[0]
    for owner in owners:
        flat = archive_flat(owner) if isinstance(owner, JobArchive) else job_is_flat(owner)
        if not flat:
            continue
        lists = ([run.get("changed") for run in owner.runs or []] if isinstance(owner, JobArchive) else
                 list(db.scalars(select(CatalogRun.changed).where(CatalogRun.job_id == owner.id).order_by(CatalogRun.id))))
        for changed in lists:
            for path, value in (changed or {}).items():
                if value[0] == folder and copy_path(folder, path, value[1]) == r.path:
                    return flat_copy(path, folder, value[1], latest_folders(lists))
    return r.path


def key_files(db, machine_id, target_type, target, folders):
    # Tarihsiz işte o yedeklerin hedefin kökündeki kilitli şifre dosyaları
    rows = db.scalars(select(BackupKey).where(BackupKey.machine_id == machine_id, BackupKey.target_type == target_type,
                                              BackupKey.target == target, BackupKey.folder.in_(list(folders))))
    return [KEY_FILE_PREFIX + row.folder + "-" + row.id for row in rows]


def flat_retention_plan(db, job, oldest, following):
    """Tarihsiz işte "son N": en eski yedeğin (oldest) kopyaları. Sonraki yedeğin (next) halinde hâlâ duranlar next'e
    aktarılır (katalogda; hedefte sadece tarihli adı değişir, en güncel hal düz adda kalır), diğerleri silinir.
    move: katalogdaki yollar (servisin kayıtları için); rename / delete: hedefteki gerçek adlar."""
    runs = db.scalars(select(CatalogRun.changed).where(CatalogRun.job_id == job.id).order_by(CatalogRun.id)).all()
    latest = latest_folders(runs)
    state = catalog_state(db, job.id, following.id)
    move, rename, remove = [], [], []
    for path, (folder, zipped, _, _) in sorted((oldest.changed or {}).items()):
        if folder != oldest.folder:
            continue   # kopyası başka yedekte (Taşı + incremental)
        src = flat_copy(path, oldest.folder, zipped, latest)
        if state.get(path, [None])[0] == oldest.folder:
            after = dict(latest)
            if latest.get(path) == oldest.folder:
                after[path] = following.folder
            dst = flat_copy(path, following.folder, zipped, after)
            move.append([copy_path(oldest.folder, path, zipped), copy_path(following.folder, path, zipped)])
            if src != dst:
                rename.append([src, dst])
        else:
            remove.append(src)
    remove += key_files(db, job.machine_id, job.target_type, job.target, [oldest.folder])
    # İzleyiciye: tarihli adlar tarihle, düz adlar ve şifre dosyaları tam yolla beklenir (silinme sayılmaz)
    expect_deletion(db, job.machine_id, job.target_type, job.target,
                    [oldest.folder] + [p for p in remove if VERSION_MARK + oldest.folder not in p])
    return {"job_id": job.id, "oldest": oldest.folder, "next": following.folder, "move": move, "flat": True,
            "rename": rename, "delete": remove}


def flat_archive_files(db, archive):
    # Tarihsiz arşivin hedefteki bütün dosyaları (düz ve tarihli adlar) ve şifre dosyaları
    latest = latest_folders(run.get("changed") for run in archive.runs or [])
    files = set()
    for run in archive.runs or []:
        for path, value in (run.get("changed") or {}).items():
            if value[0] == run["folder"]:
                files.add(flat_copy(path, run["folder"], value[1], latest))
    files.update(key_files(db, archive.machine_id, archive.target_type, archive.target,
                           [run["folder"] for run in archive.runs or []]))
    return sorted(files)


def expect_deletion(db, machine_id, target_type, target, folders):
    # Silinme izleyicisine: bu tarih klasörlerini sistem kendisi silecek (saklama kuralı, panelden silme), alarm verme.
    # 24 saat geçerli; aynı klasör bir günde ikinci kez yazılmaz.
    since = (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")
    known = set(db.scalars(select(ExpectedDeletion.folder).where(
        ExpectedDeletion.machine_id == machine_id, ExpectedDeletion.target_type == target_type,
        ExpectedDeletion.target == target, ExpectedDeletion.created_at >= since)))
    for folder in folders:
        if folder not in known:
            db.add(ExpectedDeletion(machine_id=machine_id, target_type=target_type, target=target, folder=folder,
                                    created_at=datetime.now().isoformat(timespec="seconds")))


def catalog_entry(value):
    # changed içindeki bir kayıt: [tarih klasörü, zip'li mi, boyut, değişme zamanı]
    return (isinstance(value, list) and len(value) == 4 and isinstance(value[0], str)
            and BACKUP_FOLDER.match(value[0]) is not None)


def incomplete_info(value):
    # Yarım kalan yedeğin bilgisi (servisten): {"done", "total", "started"} ya da yok (None). Bozuksa False.
    if value is None:
        return None
    if not isinstance(value, dict):
        return False
    done, total, started = value.get("done"), value.get("total"), value.get("started")
    if not all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 100_000_000 for n in (done, total)):
        return False
    if started is not None:
        try:
            datetime.fromisoformat(started)
        except (TypeError, ValueError):
            return False
    return {"done": done, "total": max(total, done), "started": started}


@app.post("/machine/catalog")
def save_catalog(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis: bir yedek bitti, kaynakta şunlar değişti. Body: {job_id, source, target, folder, changed, deleted,
    # incomplete?}. incomplete: yedek yarım kaldı (servis yedek sürerken durdu, devam edilmeden yerine yeni yedek
    # başladı): sadece kopyalanabilen dosyalar gelir, kayıt Geri yükle'de "Incomplete" görünür, olay + bildirim.
    # İş bu arada silinmiş ya da kaynağı/hedefi değişmişse kayıt eskidir: alınmaz ama servis tekrar göndermesin diye
    # "saved" döner.
    changed, deleted, folder = body.get("changed") or {}, body.get("deleted") or [], body.get("folder")
    incomplete = incomplete_info(body.get("incomplete"))
    if (not isinstance(changed, dict) or not isinstance(deleted, list) or not isinstance(folder, str)
            or not BACKUP_FOLDER.match(folder) or not all(catalog_entry(v) for v in changed.values())
            or not all(isinstance(p, str) for p in deleted) or incomplete is False):
        raise HTTPException(400, "bad_catalog")
    with Session() as db, db.begin():
        job = db.get(Job, body.get("job_id")) if isinstance(body.get("job_id"), int) else None
        if job is None or job.machine_id != machine_id or (job.source, job.target) != (body.get("source"), body.get("target")):
            return {"saved": False}
        if incomplete:
            report_incomplete(db, job, folder, incomplete)
            if not changed and not deleted:
                return {"saved": True, "retention": None}   # hiç dosya kopyalanamamış: geri yüklenecek bir şey yok
        last = db.scalar(select(CatalogRun).where(CatalogRun.job_id == job.id).order_by(CatalogRun.id.desc()).limit(1))
        if last is not None and last.folder == folder:
            # Aynı yedeğin devamı (büyük yedeğin sonraki parçası ya da hatalı dosyaların yeniden denemesi, aynı tarih
            # klasörüne): ayrı tarih olarak görünmesin, birleşir
            gone = set(deleted)   # büyük yedekler parça parça gelir: aramalar hızlı olsun
            last.deleted = [p for p in (last.deleted or []) if p not in changed] + deleted
            last.changed = {p: v for p, v in (last.changed or {}).items() if p not in gone} | changed
            if incomplete:
                last.incomplete = incomplete
        else:
            db.add(CatalogRun(job_id=job.id, folder=folder, created_at=datetime.now().isoformat(timespec="seconds"),
                              changed=changed, deleted=deleted, incomplete=incomplete))
        db.flush()
        # retention: son N yedek aşıldıysa en eski yedeğin silinme planı (servis uygular, /machine/retention/done)
        return {"saved": True, "retention": retention_plan(db, job)}


def report_incomplete(db, job, folder, incomplete):
    # Yarım kalan yedek: olay akışına bir satır ve işin kanallarına bildirim (kullanıcı o tarihin yedeğinin eksik
    # olduğunu bilsin; kopyalanabilenler Geri yükle'de "Incomplete" olarak duruyor)
    machine = db.get(Machine, job.machine_id)
    if machine is None or machine.account_id is None:
        return
    started = incomplete.get("started")
    params = {"done": incomplete["done"], "total": incomplete["total"]}
    add_event(db, machine.account_id, machine.id, "run_incomplete", job.source + " -> " + job.target, params)
    details = [("mail.row.source", job.source, True),
               ("mail.row.target", {"target": job.target, "type": job.target_type}, True)]
    if started:
        details.append(("mail.row.started", {"date": datetime.fromisoformat(started)}, False))
    details.append(("mail.row.copied", "%d / %d" % (incomplete["done"], incomplete["total"]), False))
    notify(db, machine.account_id, machine.id, machine.name, "run_incomplete", details, job_id=job.id, params=params)


@app.post("/machine/retention/check")
def retention_check(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis: yedek bitti ama kaynakta değişiklik yoktu (katalog gönderilmedi). "Son N yedek" ayarı düşürüldüyse
    # fazlalar yine silinsin diye plan sorulur. Body: {job_id, source, target}
    with Session() as db, db.begin():   # plan, silinecek klasörü izleyiciye bildirir (yazar)
        job = db.get(Job, body.get("job_id")) if isinstance(body.get("job_id"), int) else None
        if job is None or job.machine_id != machine_id or (job.source, job.target) != (body.get("source"), body.get("target")):
            return {"retention": None}
        return {"retention": retention_plan(db, job)}


@app.post("/machine/deletions")
def local_deletions(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis: yerel (ya da ağdaki) hedefteki yedekler panelin dışından silindi ya da geri geldi.
    # Body: {job_id, target, deleted: [yol], restored: [yol]}; yol: "2026-12-07_02-00-00/alt/a.txt.zip".
    # Sayma ve sorun bulut izleyicisiyle aynı kodla (watcher.py): tek bildirim, panelde canlı sayı, "Bilerek sildim".
    import watcher
    deleted, restored = body.get("deleted") or [], body.get("restored") or []
    if not isinstance(deleted, list) or not isinstance(restored, list) or len(deleted) > 5000 or len(restored) > 5000:
        raise HTTPException(400, "invalid_body")

    def clean(items):
        return [i for i in items if isinstance(i, str) and 0 < len(i) <= 2000 and ".." not in i.split("/")]

    with Session() as db, db.begin():
        job = db.get(Job, body.get("job_id")) if isinstance(body.get("job_id"), int) else None
        machine = db.get(Machine, machine_id)
        if (job is None or job.machine_id != machine_id or job.target_type != "local" or job.target != body.get("target")
                or machine.account_id is None):
            raise HTTPException(404, "job_not_found")
        watcher.record_restored(db, machine.account_id, "local", machine_id, job.id, job.source, job.target,
                                clean(restored))
        panel_mark(db, machine.account_id, "overview")   # silinme sayısı canlı artsın
        watcher.record_deleted(db, machine.account_id, "local", machine_id, job.id, job.source, job.target,
                               clean(deleted))
    return {"saved": True}


@app.post("/machine/retention/done")
def retention_done(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis: en eski yedeğin klasörü silindi, gereken dosyalar bir sonrakine taşındı. Body: {job_id, source, target,
    # oldest, next}. Katalogda iki yedek birleşir: next kaynağın o andaki halini tek başına anlatır, oldest kalkar
    # (Geri yükle'deki tarih listesinden de). Hâlâ fazla yedek varsa sıradaki plan döner.
    with Session() as db, db.begin():
        job = db.get(Job, body.get("job_id")) if isinstance(body.get("job_id"), int) else None
        if job is None or job.machine_id != machine_id or (job.source, job.target) != (body.get("source"), body.get("target")):
            return {"saved": False}
        runs = db.scalars(select(CatalogRun).where(CatalogRun.job_id == job.id).order_by(CatalogRun.id).limit(2)).all()
        if len(runs) < 2 or (runs[0].folder, runs[1].folder) != (body.get("oldest"), body.get("next")):
            return {"saved": False, "retention": retention_plan(db, job)}   # katalog bu arada değişmiş
        oldest, following = runs
        state = catalog_state(db, job.id, following.id)
        following.changed = {path: [following.folder if folder == oldest.folder else folder, zipped, size, modified]
                             for path, (folder, zipped, size, modified) in state.items()}
        following.deleted = []
        db.delete(oldest)
        db.flush()
        return {"saved": True, "retention": retention_plan(db, job)}


@app.get("/jobs/{job_id}/catalog")
def get_catalog_runs(job_id: int, account_id: int = Depends(require_login)):
    # Panel (Geri yükle): katalogdaki yedekler, en yenisi en üstte -> takvimde yedek olan günler ve o günün yedekleri.
    # files: o yedekte kopyalanan dosya sayısı
    with Session() as db:
        job = own_job(db, job_id, account_id)
        rows = db.execute(select(CatalogRun.id, CatalogRun.folder, CatalogRun.changed, CatalogRun.incomplete)
                          .where(CatalogRun.job_id == job_id).order_by(CatalogRun.id.desc())).all()
        locked = encrypted_folders(db, job.machine_id, job.target_type, job.target)
        return [{"id": row.id, "folder": row.folder, "files": len(row.changed or {}), "incomplete": row.incomplete,
                 "encrypted": row.folder in locked} for row in rows]


@app.get("/jobs/{job_id}/catalog/{run_id}")
def get_catalog_state(job_id: int, run_id: int, only: Optional[str] = None, account_id: int = Depends(require_login)):
    # Panel (Geri yükle): kaynağın o yedekteki hali. O yedeğe kadarki kayıtlar sırayla uygulanır.
    # only=run: sadece o yedekte kopyalanan dosyalar (hedefteki o tarih klasörünün içi; servise sormadan, katalogdan)
    # path: kaynağa göre yol; copy: hedefteki kopyanın yolu (indirme isteği bunu kullanır); folder: kopyanın klasörü
    with Session() as db:
        own_job(db, job_id, account_id)
        run = db.scalar(select(CatalogRun).where(CatalogRun.id == run_id, CatalogRun.job_id == job_id))
        if run is None:
            raise HTTPException(404, "catalog_not_found")
        files = dict(run.changed or {}) if only == "run" else catalog_state(db, job_id, run_id)
    return [{"path": path, "folder": folder, "size": size, "modified": modified, "copy": copy_path(folder, path, zipped)}
            for path, (folder, zipped, size, modified) in sorted(files.items())]


SEARCH_LIMIT = 500   # "Tüm yedeklerde ara": en fazla kaç dosya döner (her dosyanın bütün sürümleriyle)


def search_versions(changed_list, q):
    """Bütün yedeklerde arama: adı (yolu) q'yu içeren dosyalar ve her birinin hedefteki bütün sürümleri.
    changed_list: yedeklerin changed kayıtları. Aynı kopya (tarih klasörü + yol) birden fazla kayıtta geçebilir
    (eski yedek silinince bir sonrakine birleşir): bir kez sayılır. Dosyalar yola göre, sürümler en yenisi önce.
    -> {"files": [{"path", "versions": [{folder, size, modified, copy}]}], "more": sınırdan fazla dosya var mı}"""
    q = q.strip().lower()
    if not q or len(q) > 200:
        raise HTTPException(400, "bad_search")
    found = {}
    for changed in changed_list:
        for path, (folder, zipped, size, modified) in (changed or {}).items():
            if q in path.lower():
                found.setdefault(path, {})[folder] = {"folder": folder, "size": size, "modified": modified,
                                                      "copy": copy_path(folder, path, zipped)}
    paths = sorted(found)
    return {"files": [{"path": path, "versions": [found[path][f] for f in sorted(found[path], reverse=True)]}
                      for path in paths[:SEARCH_LIMIT]],
            "more": len(paths) > SEARCH_LIMIT}


@app.get("/jobs/{job_id}/search")
def search_catalog(job_id: int, q: str = "", account_id: int = Depends(require_login)):
    # Panel (Geri yükle, "All backups"): işin bütün yedeklerinde dosya adı araması (tarih bilmeden dosya bulmak için)
    with Session() as db:
        own_job(db, job_id, account_id)
        changed_list = db.scalars(select(CatalogRun.changed).where(CatalogRun.job_id == job_id)).all()
    return search_versions(changed_list, q)


# ---------------- Eski yedekler (silinen ya da değişen işler) ----------------
def archive_catalog(db, account_id, job_id, machine_id, source, target_type, target, reason, flat=None):
    # İşin katalog kayıtları arşive taşınır (yedekleri hedefte kalır). Kaydı yoksa (hiç yedek yok) arşiv oluşmaz.
    # flat: yedekler tarihsiz mi (verilmezse işin şimdiki ayarı); her kayıtta "flat" olarak saklanır
    runs = db.scalars(select(CatalogRun).where(CatalogRun.job_id == job_id).order_by(CatalogRun.id)).all()
    if not runs:
        return None
    if flat is None:
        flat = job_is_flat(db.get(Job, job_id))
    archive = JobArchive(account_id=account_id, machine_id=machine_id, source=source, target_type=target_type,
                         target=target, reason=reason, archived_at=datetime.now().isoformat(timespec="seconds"),
                         runs=[{"id": r.id, "folder": r.folder, "changed": r.changed or {}, "deleted": r.deleted or [],
                                "incomplete": r.incomplete, **({"flat": True} if flat else {})} for r in runs])
    db.add(archive)
    db.execute(delete(CatalogRun).where(CatalogRun.job_id == job_id))
    db.flush()
    return archive


def request_archive_delete(db, archive):
    # Arşivin yedeklerini silme isteği: servis hedefteki tarih klasörlerini siler (/restore/requests/{id}/done),
    # sonra arşiv silinir. Bekleyen istek varsa yenisi açılmaz.
    if archive.delete_request_id:
        pending = db.get(RestoreRequest, archive.delete_request_id)
        if pending is not None and pending.status == "pending":
            return pending.id
    if archive_flat(archive):
        files = flat_archive_files(db, archive)   # tarihsiz: düz ve tarihli adlar, şifre dosyaları
    else:
        files = sorted({run["folder"] for run in archive.runs or []})
    request = RestoreRequest(machine_id=archive.machine_id, source=archive.source, target=archive.target,
                             target_type=archive.target_type, kind="delete", status="pending", files=files,
                             created_at=datetime.now().isoformat(timespec="seconds"))
    expect_deletion(db, archive.machine_id, archive.target_type, archive.target, request.files)
    db.add(request)
    db.flush()
    archive.delete_request_id = request.id
    return request.id


def own_archive(db, archive_id, account_id):
    # Arşiv bu hesabın ve makinesi hâlâ bu hesapta olmalı
    archive = db.scalar(select(JobArchive).where(JobArchive.id == archive_id, JobArchive.account_id == account_id,
                                                 JobArchive.machine_id.in_(own_machines(account_id))))
    if archive is None:
        raise HTTPException(404, "archive_not_found")
    return archive


def archive_state(archive, run_id, only=None):
    # Arşivde kaynağın o yedekteki hali (catalog_state ile aynı kural) ya da only=run: sadece o yedekte kopyalananlar
    files = {}
    for run in archive.runs or []:
        if run["id"] > run_id:
            break
        if only == "run" and run["id"] != run_id:
            continue
        for path in run.get("deleted") or []:
            files.pop(path, None)
        files.update(run.get("changed") or {})
    return files


def restore_error_value(request):
    # İsteğin hatası: kod + değerler (JSON) ya da eski kayıtlarda düz yazı
    try:
        return json.loads(request.error) if request.error else "—"
    except ValueError:
        return request.error


@app.get("/archives")
def get_archives(account_id: int = Depends(require_login)):
    # Panel (Geri yükle): silinen / değişen işlerin eski yedekleri. deleting: silme isteği bekliyor;
    # delete_error: servis silemedi (tekrar denenebilir)
    with Session() as db:
        rows = db.scalars(select(JobArchive).where(JobArchive.account_id == account_id,
                                                   JobArchive.machine_id.in_(own_machines(account_id)))
                          .order_by(JobArchive.id.desc())).all()
        result = []
        for a in rows:
            request = db.get(RestoreRequest, a.delete_request_id) if a.delete_request_id else None
            result.append({"id": a.id, "machine_id": a.machine_id, "source": a.source, "target_type": a.target_type,
                           "target": a.target, "reason": a.reason, "archived_at": a.archived_at,
                           "deleting": bool(request and request.status == "pending"),
                           "delete_request_id": a.delete_request_id,
                           "delete_error": restore_error_value(request) if request is not None and request.status == "error"
                           else None})
        return result


@app.get("/archives/{archive_id}/catalog")
def get_archive_runs(archive_id: int, account_id: int = Depends(require_login)):
    # Panel (Geri yükle): arşivdeki yedekler, en yenisi en üstte (/jobs/{id}/catalog ile aynı biçim)
    with Session() as db:
        archive = own_archive(db, archive_id, account_id)
        locked = encrypted_folders(db, archive.machine_id, archive.target_type, archive.target)
        return [{"id": r["id"], "folder": r["folder"], "files": len(r.get("changed") or {}),
                 "incomplete": r.get("incomplete"), "encrypted": r["folder"] in locked} for r in reversed(archive.runs or [])]


@app.get("/archives/{archive_id}/catalog/{run_id}")
def get_archive_state(archive_id: int, run_id: int, only: Optional[str] = None,
                      account_id: int = Depends(require_login)):
    # Panel (Geri yükle): arşivde kaynağın o yedekteki hali (/jobs/{id}/catalog/{run_id} ile aynı biçim)
    with Session() as db:
        archive = own_archive(db, archive_id, account_id)
        if not any(r["id"] == run_id for r in archive.runs or []):
            raise HTTPException(404, "catalog_not_found")
        files = archive_state(archive, run_id, only)
    return [{"path": path, "folder": folder, "size": size, "modified": modified, "copy": copy_path(folder, path, zipped)}
            for path, (folder, zipped, size, modified) in sorted(files.items())]


@app.get("/archives/{archive_id}/search")
def search_archive(archive_id: int, q: str = "", account_id: int = Depends(require_login)):
    # Panel (Geri yükle, "All backups"): arşivin bütün yedeklerinde arama (/jobs/{id}/search ile aynı biçim)
    with Session() as db:
        archive = own_archive(db, archive_id, account_id)
        changed_list = [r.get("changed") for r in archive.runs or []]
    return search_versions(changed_list, q)


@app.post("/archives/{archive_id}/delete")
def delete_archive(archive_id: int, account_id: int = Depends(require_confirmed)):
    # Panel (Geri yükle): eski yedekleri hedeften sil. Servis siler (makine kapalıysa açılınca), sonra arşiv kalkar.
    with Session() as db, db.begin():
        archive = own_archive(db, archive_id, account_id)
        audit("old_backups_deleted", account_id, risky=True, db=db, job=audit_job(db, archive))
        request_id = request_archive_delete(db, archive)
        machine_id = archive.machine_id
    ring(machine_id, "restore")
    return {"id": request_id}


@app.post("/restore/list")
def restore_list(job: dict = Body(), account_id: int = Depends(require_login)):
    # Body: {"job_id"} -> işin hedefindeki dosyaları listeleme isteği
    return create_restore(job.get("job_id"), "list", account_id)


@app.post("/restore/file")
def restore_file(job: dict = Body(), account_id: int = Depends(require_login)):
    # Body: {"job_id", "path"} ya da {"archive_id", "path"} (eski yedek) -> tek bir dosyayı getirme isteği
    if not restore_path_ok(job.get("path")):
        raise HTTPException(400, "restore_path_invalid")
    audit("restore_requested", account_id, files=1)
    if job.get("archive_id") is not None:
        with Session() as db, db.begin():
            archive = own_archive(db, job.get("archive_id"), account_id)
            request = RestoreRequest(machine_id=archive.machine_id, source=archive.source, target=archive.target,
                                     target_type=archive.target_type, kind="file", path=job.get("path"),
                                     status="pending", created_at=datetime.now().isoformat(timespec="seconds"))
            db.add(request)
            db.flush()
        ring(request.machine_id, "restore")
        return {"id": request.id}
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
    with Session() as db, db.begin():
        add_event(db, account_id, r["machine_id"], "restore", params={"path": r["path"]})
    return FileResponse(path, filename=name, background=BackgroundTask(os.remove, path))


# ---- Buluttan doğrudan indirme (Drive, pCloud ...: targets.json'da cloud_account olan türler) ----
# Makineye sorulmaz: sunucu dosyayı şirketin bulut hesabından alır ve okurken tarayıcıya gönderir (beklemeden,
# makine kapalıyken de). Tek dosya kendi adıyla iner; birden fazla dosya tek zip: restore-2026-12-21_21-38.zip,
# içinde her yedek tarihi bir klasör ("2026-12-05 02-00/Muhasebe/Rapor.docx": aynı dosyanın iki sürümü çakışmaz).
# Sıkıştırılmış işlerin kopyaları (hedefte .zip / .7z) açılır: dosyanın kendisi iner.
# Akış: panel POST /restore/direct ile dosyaları bildirir (sahiplik, yol ve bulut hesabı burada kontrol edilir),
# tek kullanımlık bir numara alır, tarayıcı GET /restore/direct/{numara} ile indirir.
DIRECT_TTL = 600   # numara 10 dakika geçerli
DIRECT_MAX = 5000   # bir indirmede en fazla kaç dosya
direct_tickets = {}   # numara -> {"account_id", "items", "expires"} (API tek süreç çalışır: hafıza yeterli)
direct_lock = threading.Lock()


def direct_item(db, item, account_id):
    """Panelden gelen bir dosya {job_id | archive_id, copy, path} -> indirilecek dosyanın bilgileri.
    copy: hedefteki kopya ("2026-12-05_02-00-00/Muhasebe/Rapor.docx[.zip|.7z]"); path: kaynağa göre yol."""
    copy, path = item.get("copy"), item.get("path")
    if not restore_path_ok(copy) or not isinstance(path, str):
        raise HTTPException(400, "restore_path_invalid")
    folder = copy.split("/")[0]
    zipped = copy_compression(copy, folder, path)
    if zipped is None:
        raise HTTPException(400, "restore_path_invalid")
    if item.get("archive_id") is not None:
        owner = own_archive(db, item.get("archive_id"), account_id)
    else:
        owner = own_job(db, item.get("job_id"), account_id)
    if owner.target_type not in cloud.cloud_kinds():
        raise HTTPException(400, "restore_not_cloud")
    copy = physical_copy(db, owner, copy, path, folder, zipped)   # tarihsiz işte buluttaki gerçek adı
    return {"kind": owner.target_type, "target": owner.target, "machine_id": owner.machine_id, "copy": copy,
            "path": path, "folder": folder, "zipped": zipped}


@app.post("/restore/direct")
def restore_direct(body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel (Geri yükle): bulut hedefli dosyaları doğrudan indirme. Body: {"items": [{job_id | archive_id, copy, path}]}
    # 404 cloud_account_missing / 409 cloud_token_invalid / 502 cloud_unreachable: bulut hesabı kullanılamıyor;
    # 404 cloud_file_missing: (tek dosyada) dosya bulutta yok
    items = body.get("items")
    if not isinstance(items, list) or not items or len(items) > DIRECT_MAX or not all(isinstance(i, dict) for i in items):
        raise HTTPException(400, "restore_items_invalid")
    audit("restore_downloaded", account_id, files=len(items))
    with Session() as db:
        files = [direct_item(db, item, account_id) for item in items]
        accounts = {kind: db.scalar(select(CloudAccount).where(CloudAccount.account_id == account_id, CloudAccount.kind == kind))
                    for kind in {f["kind"] for f in files}}
    for kind, row in accounts.items():
        if row is None:
            raise HTTPException(404, "cloud_account_missing")
    # Bulut hesabı çalışıyor mu (geçici anahtar alınır); tek dosyada dosyanın bulutta olduğu da şimdi anlaşılır
    try:
        for row in accounts.values():
            cloud.machine_token(row)
        if len(files) == 1:
            cloud.open_file(accounts[files[0]["kind"]], files[0]["target"], files[0]["copy"]).close()
    except cloud.CloudError as error:
        raise HTTPException(*{"cloud.token_invalid": (409, "cloud_token_invalid"),
                               "cloud.not_found": (404, "cloud_file_missing")}.get(error.code, (502, "cloud_unreachable")))
    ticket = secrets.token_urlsafe(24)
    with direct_lock:
        now = time.time()
        for key in [k for k, v in direct_tickets.items() if v["expires"] < now]:
            del direct_tickets[key]
        direct_tickets[ticket] = {"account_id": account_id, "items": files, "expires": now + DIRECT_TTL}
    return {"id": ticket}


def attachment(name):
    # İndirilen dosyanın adı (Türkçe harfler de: filename* UTF-8; eski tarayıcılar için ASCII karşılığı)
    from urllib.parse import quote
    plain = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in name)
    return 'attachment; filename="%s"; filename*=UTF-8\'\'%s' % (plain, quote(name, safe=""))


SEVENZIP_SIGNATURE = b"7z\xbc\xaf\x27\x1c"
SEVENZIP_DICT = 8 * 1024 * 1024   # servisin 7z'lerindeki sözlük boyutu (servis hep bunu kullanır)


def sevenzip_chunks(chunks):
    """Servisin tek dosyalık 7z'si: içindeki dosyanın parçaları, baştan sona okurken (bekletmeden). Servis 7z'yi hep
    aynı düzende yazar: 32 baytlık başlık, hemen ardından LZMA2 verisi, dosya bilgisi en sonda (okunmasına gerek yok)."""
    import lzma
    import struct
    import zlib
    chunks = iter(chunks)
    buffer = b""
    while len(buffer) < 32:
        part = next(chunks, b"")
        if not part:
            raise ValueError("7z ended early")
        buffer += part
    tail = buffer[12:32]
    if buffer[:6] != SEVENZIP_SIGNATURE or struct.unpack("<I", buffer[8:12])[0] != zlib.crc32(tail):
        raise ValueError("unsupported 7z")
    left = struct.unpack("<Q", tail[:8])[0]   # sıkıştırılmış verinin boyutu (boş dosyada 0)
    data = buffer[32:]
    decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_RAW,
                                         filters=[{"id": lzma.FILTER_LZMA2, "dict_size": SEVENZIP_DICT}])
    packed = left
    while left:
        if not data:
            data = next(chunks, b"")
            if not data:
                raise ValueError("7z ended early")
        part, data = data[:left], data[left:]
        left -= len(part)
        out = decompressor.decompress(part, max_length=1024 * 1024)
        while True:
            if out:
                yield out
            if decompressor.eof or decompressor.needs_input:
                break
            out = decompressor.decompress(b"", max_length=1024 * 1024)
    if packed and not decompressor.eof:
        raise ValueError("7z ended early")


def sevenzip_layout(header):
    # Servisin yazdığı tek dosyalık 7z'nin başlığı: {"packed", "coders": [(id, ayar)], "unpack": [boyutlar]} (servisle aynı)
    def number(pos):
        first, pos, mask, value = header[pos], pos + 1, 0x80, 0
        for i in range(8):
            if not first & mask:
                return value | ((first & (mask - 1)) << (8 * i)), pos
            value |= header[pos] << (8 * i)
            pos, mask = pos + 1, mask >> 1
        return value, pos
    layout = {"packed": 0, "coders": [], "unpack": []}
    if header[0] != 0x01 or header[1] != 0x04:
        return layout
    _, pos = number(3)
    _, pos = number(pos)
    layout["packed"], pos = number(pos + 1)
    pos += 3
    _, pos = number(pos)
    count, pos = number(pos + 1)
    for _ in range(count):
        flag = header[pos]
        coder_id = header[pos + 1:pos + 1 + (flag & 0x0F)]
        pos += 1 + (flag & 0x0F)
        props = b""
        if flag & 0x20:
            size, pos = number(pos)
            props, pos = header[pos:pos + size], pos + size
        layout["coders"].append((coder_id, props))
    for _ in range(count - 1):
        _, pos = number(pos)
        _, pos = number(pos)
    pos += 1
    for _ in range(count):
        size, pos = number(pos)
        layout["unpack"].append(size)
    return layout


SEVENZIP_AES_ID = b"\x06\xf1\x07\x01"


def sevenzip_file_chunks(path, account_id):
    """Sunucudaki 7z dosyası (servisin gönderdiği ya da buluttan inen): içindeki dosyanın parçaları. Şifreliyse
    (servisin şifreli yedeği) arşivdeki numaranın şifresiyle çözülür; şifre bu hesabın bir makinesine ait olmalı."""
    import lzma
    import struct
    import zlib
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    with open(path, "rb") as f:
        start = f.read(32)
        tail = start[12:32]
        if start[:6] != SEVENZIP_SIGNATURE or struct.unpack("<I", start[8:12])[0] != zlib.crc32(tail):
            raise ValueError("unsupported 7z")
        packed, header_size, header_crc = struct.unpack("<QQI", tail)
        f.seek(32 + packed)
        header = f.read(header_size)
        if zlib.crc32(header) != header_crc:
            raise ValueError("7z header damaged")
        layout = sevenzip_layout(header)
        coders = [coder_id for coder_id, _ in layout["coders"]]
        f.seek(0)
        if SEVENZIP_AES_ID not in coders:
            yield from sevenzip_chunks(iter(lambda: f.read(1024 * 1024), b""))
            return
        props = layout["coders"][coders.index(SEVENZIP_AES_ID)][1]
        salt_size = ((props[0] >> 7) & 1) + (props[1] >> 4)
        iv_size = ((props[0] >> 6) & 1) + (props[1] & 0x0F)
        salt, iv = props[2:2 + salt_size], props[2 + salt_size:2 + salt_size + iv_size]
        key = sevenzip_key(backup_password(salt.hex(), account_id), salt)
        decryptor = Cipher(algorithms.AES(key), modes.CBC(iv + b"\0" * (16 - len(iv)))).decryptor()
        remaining = layout["unpack"][1]   # şifre çözülmüş verinin gerçek boyutu (sondaki dolgu atılır)
        decompressor = None
        if coders[0] == b"\x21":
            decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_RAW,
                                                 filters=[{"id": lzma.FILTER_LZMA2, "dict_size": SEVENZIP_DICT}])
        f.seek(32)
        left = packed
        while left:
            chunk = f.read(min(1024 * 1024, left))
            if not chunk:
                raise ValueError("7z ended early")
            left -= len(chunk)
            chunk = decryptor.update(chunk)
            chunk, remaining = chunk[:remaining], remaining - min(remaining, len(chunk))
            if decompressor is None:
                if chunk:
                    yield chunk
                continue
            out = decompressor.decompress(chunk, max_length=1024 * 1024)
            while True:
                if out:
                    yield out
                if decompressor.eof or decompressor.needs_input:
                    break
                out = decompressor.decompress(b"", max_length=1024 * 1024)
        if decompressor is not None and packed and not decompressor.eof:
            raise ValueError("7z ended early (wrong key?)")


def cloud_chunks(response, zipped, account_id=None, spool=False):
    """Buluttan gelen dosyanın parçaları. zipped: servisin tek dosyalık zip'i ya da 7z'si (sıkıştırılmış işler):
    okurken açılır, dosyanın kendisi verilir (baştan sona okunur, bekletmeden)."""
    try:
        if not zipped:
            yield from response.iter_content(1024 * 1024)
            return
        if zipped == "7z" and spool:
            # Şifreli olabilir: şifre çözmek için arşivin sonundaki bilgi gerekir. Dosya önce sunucuya iner (geçici),
            # sonra açılır; bittiğinde silinir
            os.makedirs(RESTORE_DIR, exist_ok=True)
            temp = os.path.join(RESTORE_DIR, "cloud-" + secrets.token_hex(8))
            try:
                with open(temp, "wb") as f:
                    for chunk in response.iter_content(1024 * 1024):
                        f.write(chunk)
                yield from sevenzip_file_chunks(temp, account_id)
            finally:
                if os.path.exists(temp):
                    os.remove(temp)
            return
        if zipped == "7z":
            yield from sevenzip_chunks(response.iter_content(1024 * 1024))
            return
        import struct
        import zlib
        buffer = b""
        chunks = response.iter_content(1024 * 1024)
        while len(buffer) < 30:
            buffer += next(chunks)
        signature, _, flags, method = struct.unpack("<IHHH", buffer[:10])
        name_len, extra_len = struct.unpack("<HH", buffer[26:30])
        # Servis tek dosyayı her zaman sıkıştırarak (deflate) zipler; deflate verisi kendi sonunu bilir
        if signature != 0x04034B50 or method != 8 or flags & 1:
            raise ValueError("unsupported zip")
        start = 30 + name_len + extra_len
        while len(buffer) < start:
            buffer += next(chunks)
        data = buffer[start:]
        inflate = zlib.decompressobj(-15)
        while True:
            if data:
                out = inflate.decompress(data)
                if out:
                    yield out
                if inflate.eof:
                    return
            data = next(chunks)
    except StopIteration:
        raise ValueError("zip ended early")
    finally:
        response.close()


def unique_name(name, used):
    # Zip'te aynı ad iki kez olmasın (farklı işlerden aynı tarih ve yol): "a (2).txt"
    if name not in used:
        used.add(name)
        return name
    base, dot, ext = name.rpartition(".")
    if not dot or "/" in ext:
        base, ext = name, ""
    n = 2
    while True:
        candidate = "%s (%d)%s" % (base, n, ("." + ext) if ext else "")
        if candidate not in used:
            used.add(candidate)
            return candidate
        n += 1


class ZipSink:
    # Zip'in yazıldığı yer: yazılanlar biriktirilir, tarayıcıya parça parça gönderilir (zip diske yazılmaz)
    def __init__(self):
        self.parts = []

    def write(self, data):
        self.parts.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def take(self):
        data, self.parts = b"".join(self.parts), []
        return data


def zip_stream(items, opener, errors_title, failed=None, on_done=None):
    """Dosyaları okuyup zip olarak verir. opener(item): dosyanın parçaları (buluttan ya da makinenin gönderdiği
    geçici dosyadan). Bir dosya alınamazsa zip yarıda kalmaz: kalanlar devam eder, alınamayanlar (ve baştan
    alınamamış olanlar: failed) sona restore-errors.txt olarak yazılır. on_done: zip sonuna kadar gönderilince."""
    from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
    sink, used, failed = ZipSink(), set(), list(failed or [])
    with ZipFile(sink, "w", ZIP_DEFLATED, compresslevel=1) as zf:
        for item in items:
            when = datetime.strptime(item["folder"], "%Y-%m-%d_%H-%M-%S")
            name = unique_name(when.strftime("%Y-%m-%d %H-%M") + "/" + item["path"], used)
            try:
                chunks = opener(item)
                info = ZipInfo(name, date_time=when.timetuple()[:6])
                info.compress_type = ZIP_DEFLATED
                with zf.open(info, "w", force_zip64=True) as dst:
                    for chunk in chunks:
                        dst.write(chunk)
                        if sink.parts:
                            yield sink.take()
            except Exception as error:   # buluta ulaşılamadı, dosya yok ...: bu dosya atlanır
                log.warning("restore zip: %s failed: %s", item["copy"], error)
                failed.append(item["path"] + "  (" + item["folder"] + ")")
            if sink.parts:
                yield sink.take()
        if failed:
            zf.writestr(unique_name("restore-errors.txt", used), errors_title + "\n\n" + "\n".join(failed) + "\n")
    yield sink.take()   # zip'in son kısmı (içindekiler listesi): hiçbir zaman boş değil
    if on_done:
        on_done()


@app.get("/restore/direct/{ticket}")
def restore_direct_download(ticket: str, lang: Optional[str] = None, account_id: int = Depends(require_login)):
    # Tarayıcı: POST /restore/direct'in verdiği numarayla indirir (bir kez). Dosya okundukça gönderilir.
    from fastapi.responses import StreamingResponse
    with direct_lock:
        entry = direct_tickets.get(ticket)
        if entry is not None and not entry.get("machine"):
            direct_tickets.pop(ticket)
        else:
            entry = None
    if entry is None or entry["account_id"] != account_id or entry["expires"] < time.time():
        raise HTTPException(404, "restore_link_expired")
    items = entry["items"]
    with Session() as db, db.begin():
        accounts = {kind: db.scalar(select(CloudAccount).where(CloudAccount.account_id == account_id, CloudAccount.kind == kind))
                    for kind in {i["kind"] for i in items}}
        for item in items:
            add_event(db, account_id, item["machine_id"], "restore", params={"path": item["copy"]})
            # Bu hedefte şifreli yedek varsa 7z'ler önce sunucuya inip açılır (şifre çözmek için arşivin sonu gerekir)
            item["spool"] = item["zipped"] == "7z" and db.scalar(select(BackupKey.id).where(
                BackupKey.machine_id == item["machine_id"], BackupKey.target_type == item["kind"],
                BackupKey.target == item["target"]).limit(1)) is not None
    # nginx beklemeden geçirsin (X-Accel-Buffering): dosya sunucuda birikmeden tarayıcıya gider
    headers = {"X-Accel-Buffering": "no", "Cache-Control": "no-store"}
    if len(items) == 1:
        item = items[0]
        try:
            response = cloud.open_file(accounts[item["kind"]], item["target"], item["copy"])
        except cloud.CloudError as error:
            raise HTTPException(404 if error.code == "cloud.not_found" else 502, "cloud_file_missing"
                                if error.code == "cloud.not_found" else "cloud_unreachable")
        length = response.headers.get("Content-Length")
        if length and not item["zipped"] and "Content-Encoding" not in response.headers:
            headers["Content-Length"] = length   # tarayıcı ilerlemeyi ve kalan süreyi gösterebilsin
        headers["Content-Disposition"] = attachment(item["path"].split("/")[-1])
        return StreamingResponse(cloud_chunks(response, item["zipped"], account_id, item["spool"]),
                                 media_type="application/octet-stream", headers=headers)
    title = texts(lang).get("restore.direct_errors_file", "")
    headers["Content-Disposition"] = attachment("restore-" + datetime.now().strftime("%Y-%m-%d_%H-%M") + ".zip")
    opener = lambda item: cloud_chunks(cloud.open_file(accounts[item["kind"]], item["target"], item["copy"]), item["zipped"],
                                       account_id, item["spool"])
    return StreamingResponse(zip_stream(items, opener, title), media_type="application/zip", headers=headers)


# ---- Makine üzerinden gelen dosyalar (yerel disk / ağ klasörü hedefleri): tek dosya ya da tek zip ----
# Panel her dosya için bir istek açar (/restore/file); servis dosyaları tek tek sunucuya gönderir. Hepsi bitince
# panel istekleri bildirir (POST /restore/bundle), tek kullanımlık numara alır, tarayıcı GET ile indirir: tek dosya
# kendi adıyla, birden fazlası buluttaki gibi restore-<tarih>.zip (tarih klasörleri, zip'li kopyalar açılmış).
# Alınamayan dosyalar (servisin hatası) zip'te restore-errors.txt'ye yazılır.
RESTORE_FILE_KEEP = 24 * 3600   # indirilmeyen geçici dosyalar 1 gün sonra silinir (sayfadan çıkılmış olabilir)


def local_chunks(path, zipped, account_id=None):
    # Servisin gönderdiği geçici dosyanın parçaları; sıkıştırılmış kopyaysa (zip / 7z) içindeki dosya (şifreliyse çözülür)
    if zipped == "7z":
        yield from sevenzip_file_chunks(path, account_id)
        return
    if zipped:
        from zipfile import ZipFile
        with ZipFile(path) as zf, zf.open(zf.namelist()[0]) as f:
            while chunk := f.read(1024 * 1024):
                yield chunk
        return
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            yield chunk


@app.post("/restore/bundle")
def restore_bundle(body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"items": [{"id": istek numarası, "path": kaynağa göre yol}]} (hazır ya da hatalı istekler).
    # 409 restore_nothing_ready: hiçbiri hazır değil; 410 restore_file_gone: dosya artık sunucuda yok (1 gün geçti)
    items = body.get("items")
    if not isinstance(items, list) or not items or len(items) > DIRECT_MAX or not all(isinstance(i, dict) for i in items):
        raise HTTPException(400, "restore_items_invalid")
    audit("restore_downloaded", account_id, files=len(items))
    with Session() as db:
        lang = account_language(db, account_id)   # hata yazıları (restore-errors.txt) hesabın dilinde
    files, failed = [], []
    for item in items:
        if not isinstance(item.get("id"), int) or not isinstance(item.get("path"), str):
            raise HTTPException(400, "restore_items_invalid")
        r = account_restore(item["id"], account_id)
        copy, path = r["path"], item["path"]
        folder = (copy or "").split("/")[0]
        zipped = copy_compression(copy, folder, path)
        if r["kind"] != "file" or not restore_path_ok(copy) or zipped is None:
            raise HTTPException(400, "restore_path_invalid")
        if r["status"] == "error":
            error = r["error"]
            reason = text(error["code"], error.get("params"), lang) if isinstance(error, dict) and "code" in error else str(error)
            failed.append(path + "  (" + folder + "): " + reason)
            continue
        local = os.path.join(RESTORE_DIR, str(r["id"]))
        if r["status"] not in ("ready", "downloaded") or not os.path.exists(local):
            raise HTTPException(410 if r["status"] in ("ready", "downloaded") else 409, "restore_file_gone"
                                if r["status"] in ("ready", "downloaded") else "restore_not_ready")
        files.append({"id": r["id"], "local": local, "machine_id": r["machine_id"], "copy": copy, "path": path,
                      "folder": folder, "zipped": zipped})
    if not files:
        raise HTTPException(409, "restore_nothing_ready")
    ticket = secrets.token_urlsafe(24)
    with direct_lock:
        now = time.time()
        for key in [k for k, v in direct_tickets.items() if v["expires"] < now]:
            del direct_tickets[key]
        direct_tickets[ticket] = {"account_id": account_id, "items": files, "failed": failed, "machine": True,
                                  "expires": now + DIRECT_TTL}
    return {"id": ticket}


@app.get("/restore/bundle/{ticket}")
def restore_bundle_download(ticket: str, lang: Optional[str] = None, account_id: int = Depends(require_login)):
    # Tarayıcı: POST /restore/bundle'ın verdiği numarayla indirir (bir kez). Sonuna kadar inince geçici dosyalar silinir.
    from fastapi.responses import StreamingResponse
    with direct_lock:
        entry = direct_tickets.get(ticket)
        if entry is not None and entry.get("machine"):
            direct_tickets.pop(ticket)
        else:
            entry = None
    if entry is None or entry["account_id"] != account_id or entry["expires"] < time.time():
        raise HTTPException(404, "restore_link_expired")
    items, failed = entry["items"], entry["failed"]
    with Session() as db, db.begin():
        for item in items:
            add_event(db, account_id, item["machine_id"], "restore", params={"path": item["copy"]})

    def finished():
        # Tarayıcı dosyayı sonuna kadar aldı: geçici dosyalar silinir (yarıda kalırsa 1 gün sonra silinir)
        for item in items:
            set_restore(item["id"], "downloaded")
            if os.path.exists(item["local"]):
                os.remove(item["local"])

    headers = {"X-Accel-Buffering": "no", "Cache-Control": "no-store"}
    if len(items) == 1 and not failed:
        item = items[0]
        if not item["zipped"]:
            headers["Content-Length"] = str(os.path.getsize(item["local"]))

        def single():
            yield from local_chunks(item["local"], item["zipped"], account_id)
            finished()
        headers["Content-Disposition"] = attachment(item["path"].split("/")[-1])
        return StreamingResponse(single(), media_type="application/octet-stream", headers=headers)
    title = texts(lang).get("restore.direct_errors_file", "")
    headers["Content-Disposition"] = attachment("restore-" + datetime.now().strftime("%Y-%m-%d_%H-%M") + ".zip")
    return StreamingResponse(zip_stream(items, lambda item: local_chunks(item["local"], item["zipped"], account_id), title,
                                        failed, finished), media_type="application/zip", headers=headers)


def cleanup_restore_files():
    # İndirilmeyen geçici dosyalar (panel kapatılmış, indirme yarıda kalmış ...) 1 gün sonra silinir: disk dolmasın
    if not os.path.isdir(RESTORE_DIR):
        return
    limit = time.time() - RESTORE_FILE_KEEP
    for name in os.listdir(RESTORE_DIR):
        path = os.path.join(RESTORE_DIR, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < limit:
                os.remove(path)
        except OSError:
            pass


# Servis
def own_request(request_id, machine_id):
    # Servis sadece kendi makinesine ait isteğe cevap verebilir
    if get_restore(request_id)["machine_id"] != machine_id:
        raise HTTPException(403, "restore_request_other_machine")


# ---- Kaynak klasör kontrolü ----
# İş formunda kaynak yazılınca panel sorar: klasör o makinede var mı? Servis 5 saniyede bir bekleyen kontrollere bakar,
# makinede bakıp sonucu gönderir. Makine çevrimdışıysa (ya da servisi eskiyse) kontrol yapılamaz: panel uyarır ama iş
# kaydedilebilir. Kontroller hafızada tutulur (API tek süreç çalışır), kısa sürede silinir.
PATH_CHECK_TTL = 120             # kontrol kaç saniye saklanır (iş kaydedilirken son sonuca bakılır)
PATH_CHECK_WAIT = 20             # servis bu kadar saniyede cevap vermezse "kontrol edilemedi"
PATH_CHECK_ONLINE = 60           # makinenin son durumu bu kadar saniyeden eskiyse çevrimdışı sayılır
PATH_RESULTS = ("ok", "missing", "not_folder", "no_access", "not_absolute", "system")
path_checks = {}                 # numara -> {"machine_id", "account_id", "path", "created", "result"}
path_lock = threading.Lock()


def clean_path_checks():
    limit = time.time() - PATH_CHECK_TTL
    for key in [k for k, v in path_checks.items() if v["created"] < limit]:
        del path_checks[key]


@app.post("/machines/{machine_id}/path-check")
def path_check_start(machine_id: str, body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"path": "..."} -> {"id"} ya da kontrol yapılamıyorsa {"result": "unavailable", "reason"}
    path = body.get("path")
    if not text_field(path):
        raise HTTPException(400, "path_invalid")
    with Session() as db:
        own_machine(db, machine_id, account_id)
        status, seen = current_status(db, machine_id)
    status = status if isinstance(status, dict) else {}
    seen = datetime.fromisoformat(seen) if seen else None
    if seen is not None and seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    if seen is None or (now_utc() - seen).total_seconds() > PATH_CHECK_ONLINE:
        return {"result": "unavailable", "reason": "offline"}
    if "path_check" not in (status.get("features") or []):
        return {"result": "unavailable", "reason": "old_service"}
    with path_lock:
        clean_path_checks()
        if sum(1 for v in path_checks.values() if v["account_id"] == account_id) >= 50:
            raise HTTPException(429, "too_many_requests")
        check_id = secrets.token_urlsafe(12)
        path_checks[check_id] = {"machine_id": machine_id, "account_id": account_id, "path": path.strip(),
                                 "created": time.time(), "result": None}
    ring(machine_id, "path_check")
    return {"id": check_id}


@app.get("/path-checks/{check_id}")
def path_check_result(check_id: str, account_id: int = Depends(require_login)):
    # Panel: {"result": null} (bekliyor), "ok" / "missing" / ... ya da "unavailable" (servis zamanında cevap vermedi)
    with path_lock:
        check = path_checks.get(check_id)
        if check is None or check["account_id"] != account_id:
            raise HTTPException(404, "path_check_not_found")
        if check["result"] is None and time.time() - check["created"] > PATH_CHECK_WAIT:
            return {"result": "unavailable", "reason": "no_answer"}
        return {"result": check["result"]}


@app.get("/machine/path-checks")
def path_checks_pending(machine_id: str = Depends(require_machine)):
    # Servis: bu makinenin bekleyen kaynak klasör kontrolleri
    with path_lock:
        clean_path_checks()
        return [{"id": k, "path": v["path"]} for k, v in path_checks.items()
                if v["machine_id"] == machine_id and v["result"] is None]


@app.post("/machine/path-checks/{check_id}")
def path_check_done(check_id: str, body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis: Body {"result": "ok" | "missing" | "not_folder" | "no_access" | "not_absolute"}
    result = body.get("result")
    if result not in PATH_RESULTS:
        raise HTTPException(400, "path_result_invalid")
    with path_lock:
        check = path_checks.get(check_id)
        if check is None or check["machine_id"] != machine_id:
            raise HTTPException(404, "path_check_not_found")
        check["result"] = result
        account_id = check["account_id"]
    notify_panel(account_id, "path_check")   # iş formu sonucu hemen göstersin
    return {"saved": True}


def known_bad_source(machine_id, path):
    # İş kaydedilirken: bu kaynak için yakın zamanda yapılan kontrol "yok / erişilemiyor" dediyse hata kodu
    with path_lock:
        for check in sorted(path_checks.values(), key=lambda v: v["created"], reverse=True):
            if check["machine_id"] == machine_id and check["path"] == (path or "").strip() and check["result"]:
                return None if check["result"] == "ok" else check["result"]
    return None


@app.get("/restore/pending")
def restore_pending(machine_id: str = Depends(require_machine)):
    # Servis: bu makinenin bekleyen istekleri
    with Session() as db:
        rows = db.scalars(select(RestoreRequest).where(RestoreRequest.machine_id == machine_id,
                                                       RestoreRequest.status == "pending").order_by(RestoreRequest.id))
        # files: silme isteğinde silinecek tarih klasörleri (tarihsiz işte dosyaların gerçek adları).
        # path: istenen kopya; istekte "<tarih>/<yol>" diye durur, tarihsiz işte servise hedefteki gerçek adı gider
        return [{"id": r.id, "kind": r.kind, "target": r.target, "target_type": r.target_type,
                 "path": request_physical_path(db, r) if r.kind == "file" else r.path,
                 "files": r.files if r.kind == "delete" else None} for r in rows]


@app.get("/machine/sync")
def machine_sync(machine_id: str = Depends(require_machine)):
    # Servisin 5 dakikalık sigortası (WebSocket bağlıyken zil kaçtıysa diye): işler, bekleyen geri yükleme istekleri ve
    # klasör kontrolleri tek istekte (önceden üç ayrı istekti)
    return {"jobs": machine_jobs(machine_id), "restores": restore_pending(machine_id),
            "path_checks": path_checks_pending(machine_id), "versions": release_versions()}


# ---------------- Servis güncellemesi ----------------
# Yeni sürüm: derlenen paketin yanına imza dosyası (<paket>.sig.json, tools/release_sign.py) konur. API onu imzalamaz ve
# kontrol etmez, sadece servislere iletir: imzayı servis kendi içindeki açık anahtarla kontrol eder (gizli anahtar
# sunucuda değil). API dakikada bir bakar (offline_loop); sürüm değişince bağlı servislere "update" zili çalar.
# Kademeli dağıtım: servis boş bir an bulunca (süren iş yok, 10 dakikada planlı yedek yok) sıra ister; aynı anda en
# fazla UPDATE_SLOTS makine güncellenir (hepsi birden indirse sunucunun bağlantısı yetmez). Sıra, makine yeni sürümle
# durum gönderince, servis bırakınca (hata) ya da UPDATE_SLOT_TIMEOUT dolunca boşalır. Sıra bellekte: API yeniden
# başlarsa boşalır, servisler tekrar sorar.
# Durdurma: bir sürüm en az UPDATE_HALT_MIN makinede ve denenenlerin UPDATE_HALT_RATE'inden fazlasında başarısız
# olursa (eski sürüme dönüldü, kurulamadı, 10 dakikada dönmedi) ya da bir servis imzayı geçersiz bulursa dağıtım durur:
# downloads/<paket>.halted dosyası yazılır, o sürüm servislere ve panele gösterilmez, notification.json'daki
# operator_email'e e-posta gider. Yeniden başlatmak için: .halted dosyasını sil (ya da yeni sürüm koy).
RELEASE_FILES = {"windows": WINDOWS_SETUP, "linux": LINUX_PACKAGE}
# Desteklenen en düşük servis sürümü: bir eski sürüm artık kullanılmamalıysa (güvenlik açığı, uyumsuzluk) buraya yazılır.
# Altındaki makinelere yeni iş eklenemez, panel "önce güncelleyin" der. Boş: engel yok (eski sürüme sadece uyarı).
MIN_SERVICE_VERSION = ""
UPDATE_SLOTS = 20           # aynı anda güncellenen en fazla makine (sunucunun upload hızına göre artırılabilir)
UPDATE_SLOT_TIMEOUT = 600   # sıra alan makine bu kadar saniyede yeni sürümle dönmezse sıra boşalır
UPDATE_SLOT_RETRY = 120     # sıra doluysa servis bu kadar saniye sonra tekrar sorar
update_slots = {}           # makine id -> (sürüm, sıranın verildiği zaman, monotonic)
update_slots_lock = threading.Lock()
UPDATE_HALT_MIN = 3
UPDATE_HALT_RATE = 0.05
rollouts = {}               # (os, sürüm) -> {"tried": makineler, "failed": {makine: sebep}}
update_failures = {}        # makine id -> güncellenemediği sürüm (panelde not; başarılı güncellemede silinir)
recent_updates = {}         # makine id -> (sürüm, zaman): güncelleniyor (panelde) / ulaşılamaz olursa bildirime not
update_done = {}            # makine id -> (sürüm, zaman): güncellendi (panelde bir gün gösterilir; bellekte)
UPDATING_SECONDS = 15 * 60  # sıra aldıktan sonra bu kadar süre "güncelleniyor" sayılır (kurulum en geç ~2 dakika)
UPDATE_DONE_SECONDS = 24 * 3600
_releases = {}         # os -> (dosyanın değişme zamanı, içeriği)
_release_versions = None


def releases():
    # {"windows": {"os", "version", "file", "sha256", "signature"} ya da None, "linux": ...}. Durdurulan sürüm: None
    return {os_name: None if info is None or halted(os_name, info) else info for os_name, info in all_releases().items()}


def halt_path(os_name):
    return os.path.join(DOWNLOADS_DIR, RELEASE_FILES[os_name] + ".halted")


def halted(os_name, info):
    try:
        with open(halt_path(os_name), encoding="utf-8") as f:
            return json.load(f).get("signature") == info.get("signature")
    except (OSError, ValueError, AttributeError):
        return False


def all_releases():
    result = {}
    for os_name, name in RELEASE_FILES.items():
        path = os.path.join(DOWNLOADS_DIR, name + ".sig.json")
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            result[os_name] = None
            continue
        cached = _releases.get(os_name)
        if cached is None or cached[0] != mtime:
            try:
                with open(path, encoding="utf-8") as f:
                    info = json.load(f)
                info = info if isinstance(info, dict) and isinstance(info.get("version"), str) else None
            except (OSError, ValueError):
                info = None
            cached = _releases[os_name] = (mtime, info)
        result[os_name] = cached[1]
    return result


def release_versions():
    return {os_name: info["version"] if info else None for os_name, info in releases().items()}


def version_tuple(text):
    try:
        return tuple(int(part) for part in str(text).split("."))
    except ValueError:
        return None


def version_older(version, than):
    a, b = version_tuple(version), version_tuple(than)
    return a is not None and b is not None and a < b


def current_status_version(machine_id):
    # Makinenin servis sürümü ve işletim sistemine göre sunucudaki en yeni sürüm
    with live_lock:
        entry = live_status.get(machine_id)
    status = entry["status"] if entry else None
    if not isinstance(status, dict):
        return None
    os_name = "windows" if "windows" in str(status.get("os", "")).lower() else "linux"
    latest = release_versions().get(os_name)
    return {"version": status.get("version"), "latest": latest if latest and version_older(status.get("version"), latest) else None}


def update_progress(machine_id):
    # Panel: {"updating": sürüm} (sıra aldı / "Şimdi güncelle", henüz yeni sürümle dönmedi) ya da {"updated": sürüm,
    # "updated_at": zaman} (son bir günde güncellendi). Bellekte: API yeniden başlarsa gösterilmez (loglarda durur).
    now = time.time()
    recent = recent_updates.get(machine_id)
    if recent is not None and now - recent[1] < UPDATING_SECONDS and update_failures.get(machine_id) != recent[0]:
        return {"updating": recent[0]}
    done = update_done.get(machine_id)
    if done is not None and now - done[1] < UPDATE_DONE_SECONDS:
        return {"updated": done[0], "updated_at": datetime.fromtimestamp(done[1]).isoformat(timespec="seconds")}
    return {}


def update_note(machine_id):
    # Makine güncellenirken ulaşılamaz olduysa (son 3 saatte sıra almıştı, yeni sürümle dönmedi): bildirime not
    recent = recent_updates.get(machine_id)
    if recent is None or time.time() - recent[1] > 3 * 3600:
        return []
    return [("mail.row.note", {"text": "mail.update_note", "params": {"version": recent[0]}}, False)]


def check_releases():
    # Dakikada bir: yeni sürüm konduysa bağlı bütün servislere "update" zili
    global _release_versions
    versions = release_versions()
    if _release_versions is not None and versions != _release_versions and ws_loop is not None:
        for machine_id in list(ws_connections):
            ring(machine_id, "update")
    _release_versions = versions


@app.get("/machine/update")
def machine_update(machine_id: str = Depends(require_machine)):
    # Servis: en yeni sürümlerin imza dosyaları (servis kendi işletim sistemininkine bakar)
    return releases()


@app.post("/machine/update/slot")
def update_slot(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis: güncelleme sırası. Body {"version", "os"} -> {"granted": true} ya da {"granted": false, "retry": saniye}
    os_name, version = body.get("os"), body.get("version")
    now = time.monotonic()
    timed_out = []
    with update_slots_lock:
        for other, slot in list(update_slots.items()):
            if now - slot[1] > UPDATE_SLOT_TIMEOUT:
                del update_slots[other]
                timed_out.append((other, slot))
    for other, slot in timed_out:   # 10 dakikada yeni sürümle dönmedi: başarısız sayılır (dağıtımı durdurabilir)
        record_update_failure(other, slot[2], slot[0], "timeout")
    info = releases().get(os_name) if os_name in RELEASE_FILES else None
    if info is None or info.get("version") != version:
        return {"granted": False, "retry": 3600}   # sürüm durduruldu ya da değişti: servis zil / sigortada öğrenir
    with update_slots_lock:
        granted = machine_id in update_slots or len(update_slots) < UPDATE_SLOTS
        if granted and machine_id not in update_slots:
            update_slots[machine_id] = (version, now, os_name)
            rollouts.setdefault((os_name, version), {"tried": set(), "failed": {}})["tried"].add(machine_id)
            recent_updates[machine_id] = (version, time.time())
            started = True
        else:
            started = False
    if started:
        ring_machine_panels(machine_id)   # panelde "güncelleniyor"
    return {"granted": True} if granted else {"granted": False, "retry": UPDATE_SLOT_RETRY}


def ring_machine_panels(machine_id):
    # Makinenin hesabının panellerine o makinenin "status" zili
    with Session() as db:
        machine = db.get(Machine, machine_id)
        account_id = machine.account_id if machine is not None else None
    notify_panel(account_id, "status", machine_id)


@app.post("/machine/update/release")
def update_release(body: dict = Body(None), machine_id: str = Depends(require_machine)):
    # Servis: sırayı bırakır. Body {"version", "os", "failed", "reason"}: failed ise başarısızlık sayılır
    # (sebep: rolled_back = eski sürüme dönüldü, bad_signature = imza geçersiz, ya da hata kodu)
    body = body if isinstance(body, dict) else {}
    with update_slots_lock:
        update_slots.pop(machine_id, None)
    if body.get("failed") and body.get("os") in RELEASE_FILES and isinstance(body.get("version"), str):
        record_update_failure(machine_id, body["os"], body["version"], str(body.get("reason") or "failed")[:60])
    return {"released": True}


def record_update_failure(machine_id, os_name, version, reason):
    update_failures[machine_id] = version
    recent_updates.pop(machine_id, None)
    ring_machine_panels(machine_id)   # panelde "kurulamadı"
    info = all_releases().get(os_name)
    if info is None or halted(os_name, info):
        return
    if reason == "bad_signature":
        halt_rollout(os_name, info, "bad_signature", {machine_id: reason}, 0)   # sunucudaki dosya değiştirilmiş olabilir
        return
    with update_slots_lock:
        rollout = rollouts.setdefault((os_name, version), {"tried": set(), "failed": {}})
        rollout["failed"][machine_id] = reason
        failed, tried = dict(rollout["failed"]), len(rollout["tried"])
    if version == info.get("version") and len(failed) >= UPDATE_HALT_MIN and len(failed) > UPDATE_HALT_RATE * max(1, tried):
        halt_rollout(os_name, info, "too_many_failures", failed, tried)


def halt_rollout(os_name, info, why, failed, tried):
    # Dağıtımı durdur: .halted dosyası (kalıcı: API yeniden başlasa da durur) ve sana e-posta
    try:
        with open(halt_path(os_name), "w", encoding="utf-8") as f:
            json.dump({"version": info.get("version"), "signature": info.get("signature"), "why": why,
                       "failed": failed, "tried": tried, "at": datetime.now().isoformat(timespec="seconds")}, f, indent=2)
    except OSError as error:
        log.error("Could not write the halt file for %s: %s", os_name, error)
    log.error("Service rollout halted: %s %s (%s, %d failed of %d)", os_name, info.get("version"), why, len(failed), tried)
    reasons = ", ".join("%s: %s" % (machine, reason) for machine, reason in list(failed.items())[:20])
    if why == "bad_signature":
        title = "BYKUP: %s v%s güncellemesi durduruldu (imza geçersiz)" % (os_name, info.get("version"))
        body = ("Bir servis sunucudaki %s güncellemesinin imzasını geçersiz buldu ve kurmadı. Sunucudaki paket ya da "
                "imza dosyası değiştirilmiş olabilir: sunucuyu kontrol et.\n\nRaporlayan: %s" % (RELEASE_FILES[os_name], reasons))
    else:
        title = "BYKUP: %s v%s güncellemesi durduruldu" % (os_name, info.get("version"))
        body = ("Bu sürüm %d makineden %d tanesinde başarısız oldu (eski sürüme dönüldü, kurulamadı ya da 10 dakikada "
                "dönmedi). Dağıtım durdu, diğer makineler eski sürümde çalışmaya devam ediyor.\n\nMakineler: %s"
                % (tried, len(failed), reasons))
    body += ("\n\nYeniden başlatmak için sunucuda downloads/%s.halted dosyasını sil ya da yeni bir sürüm koy."
             % RELEASE_FILES[os_name])
    threading.Thread(target=operator_mail, args=(title, body), daemon=True).start()


def operator_mail(title, body):
    # Sana (sunucunun sahibi) e-posta: notification.json'daki operator_email'e, kanal olmadan doğrudan
    settings = notification_settings()
    address = (settings or {}).get("operator_email")
    if not address:
        log.warning("operator_email is not set in notification.json: the mail was not sent (%s)", title)
        return
    message = {"owner": "backup-operator", "to": {"type": "email", "address": address}, "title": title, "text": body}
    try:
        response = notification_request(settings, "POST", "/messages", json=message)
        if response.status_code != 202:
            log.warning("The operator mail was rejected (%s): %s", response.status_code, title)
    except requests.RequestException:
        log.warning("The notification system is unreachable: the operator mail was not sent (%s)", title)


def update_slot_done(machine_id, status):
    # Yeni sürümle durum geldi: güncelleme bitti, sıra boşalır, panel notu silinir
    if machine_id in update_slots or machine_id in update_failures or machine_id in recent_updates:
        with update_slots_lock:
            slot = update_slots.get(machine_id)
            if slot is not None and status.get("version") == slot[0]:
                del update_slots[machine_id]
            if update_failures.get(machine_id) == status.get("version"):
                del update_failures[machine_id]
            recent = recent_updates.get(machine_id)
            if recent is not None and recent[0] == status.get("version"):
                del recent_updates[machine_id]
                update_done[machine_id] = (recent[0], time.time())


@app.get("/service-versions")
def service_versions(account_id: int = Depends(require_login)):
    # Panel: sunucudaki en yeni servis sürümleri (makinede eski sürüm varsa "Güncelle") ve desteklenen en düşük sürüm
    return dict(release_versions(), minimum=MIN_SERVICE_VERSION or None)


@app.post("/machines/{machine_id}/update")
def machine_update_now(machine_id: str, account_id: int = Depends(require_login)):
    # Panel: "Şimdi güncelle". Servis 30 dakikalık dağıtmayı beklemez; süren yedek ya da geri yükleme varsa bitince.
    with Session() as db:
        own_machine(db, machine_id, account_id)
    if machine_id not in ws_connections:
        raise HTTPException(409, "machine_not_connected")
    ring(machine_id, "update_now")
    with Session() as db:
        audit("update_now", account_id, machine=db.get(Machine, machine_id).name)
    version = (current_status_version(machine_id) or {}).get("latest")
    if version:
        recent_updates[machine_id] = (version, time.time())   # panelde "güncelleniyor"
        update_failures.pop(machine_id, None)
        notify_panel(account_id, "status", machine_id)
    return {"started": True}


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


@app.post("/restore/requests/{request_id}/done")
def restore_delete_done(request_id: int, machine_id: str = Depends(require_machine)):
    # Servis: silme isteğindeki klasörleri hedeften sildi -> arşiv kalkar
    own_request(request_id, machine_id)
    with Session() as db, db.begin():
        db.execute(update(RestoreRequest).where(RestoreRequest.id == request_id).values(status="ready"))
        db.execute(delete(JobArchive).where(JobArchive.delete_request_id == request_id))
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


def translate_os_error(message, lang=None):
    # Eski biçim (kodsuz) log satırlarındaki işletim sistemi hataları: [Errno numara] -> dil dosyasındaki karşılığı (errno.N)
    if not message:
        return message
    match = ERRNO_PATTERN.search(message)
    reason = texts(lang).get("errno.%s" % match.group(1)) if match else None
    if reason:
        message = message[:match.start()] + reason + (match.group(2) or "")
    return message


def capitalize(sentence, lang):
    # İlk harf büyük, dilin kuralıyla (Türkçede i -> İ; dil dosyasındaki app.html_lang'e göre)
    if not sentence:
        return sentence
    first = sentence[0]
    if first == "i" and text("app.html_lang", lang=lang) in ("tr", "az"):
        return "İ" + sentence[1:]
    return first.upper() + sentence[1:]


def format_duration(seconds, lang=None):
    # 13860 -> "3 saat 51 dakika" / "3 hours 51 minutes"
    minutes = int(seconds // 60)
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    parts = [text("duration.day", {"n": days}, lang) if days else "",
             text("duration.hour", {"n": hours}, lang) if hours else "",
             text("duration.minute", {"n": minutes}, lang) if minutes and not days else ""]
    return " ".join(p for p in parts if p) or text("duration.less_than_minute", lang=lang)


def localize(value, lang):
    # Bildirimdeki bir satırın değeri, mesajın dilinde. Değer düz yazı olabilir ya da dile göre yazılacak bir şey:
    #   {"text": kod, "params": {...}}  dil dosyasından cümle
    #   {"date": datetime}               tarih ve saat (dilin biçimiyle)
    #   {"duration": saniye}             "3 saat 51 dakika"
    #   {"error": servisin hatası}       sebep cümlesi (ilk harfi büyük)
    #   {"target": hedef, "type": tür}   "D:\Yedek (Yerel)"
    if not isinstance(value, dict):
        return value
    if "text" in value:
        return text(value["text"], value.get("params"), lang)
    if "date" in value:
        return value["date"].strftime(text("mail.date_format", lang=lang))
    if "duration" in value:
        return format_duration(value["duration"], lang)
    if "error" in value:
        return capitalize(translate_os_error(error_text(value["error"], lang), lang), lang)
    if "target" in value:
        label = texts(lang).get("target.%s.label" % value.get("type"), "")
        return value["target"] + (" (%s)" % label if label else "")
    return str(value)


def mail_title_code(kind):
    # Mesaj türünün başlığının kodu: panelin sorun ve olay başlıklarıyla aynı yazılar
    if kind == "removed":
        return "event.machine_removed"
    if kind.startswith("removed_"):   # removed_forgotten, removed_forced
        return "event.machine_" + kind[len("removed_"):]
    if kind.startswith("service_"):   # service_crashed, service_power_loss
        return "event." + kind
    if kind == "run_incomplete":
        return "event.run_incomplete_title"
    if kind.endswith("_ok"):
        return "problem.%s.resolved" % kind[:-3]
    return "problem.%s.title" % kind


def build_mail(kind, machine_name, details, panel_url, params=None, lang=None):
    # Başlık, düz metin ve HTML hâli, hesabın dilinde (lang).
    # details: [(satır adının kodu, değer, yazı tipi sabit genişlikte mi)]; değer dile göre yazılabilir (localize)
    # params: açıklama cümlesindeki değerler ({days} gibi)
    color = MAIL_BLUE if kind.endswith("_ok") or kind.startswith("removed") else MAIL_GRAY
    title = text(mail_title_code(kind), lang=lang)
    sentence = text("mail.%s.sentence" % kind, dict(params or {}, machine=machine_name), lang)
    tip = text("mail.%s.tip" % kind, lang=lang)
    if tip == "mail.%s.tip" % kind:
        tip = None   # bu türün ipucu yok
    now = datetime.now().strftime(text("mail.date_format", lang=lang))
    rows = [(text(label, lang=lang), localize(value, lang), mono) for label, value, mono in
            [("mail.row.machine", machine_name, False)] + details + [("mail.row.time", now, False)]]
    footer = text("mail.footer", lang=lang)

    lines = [title, "", sentence, ""] + ["%s: %s" % (label, value) for label, value, _ in rows]
    if tip:
        lines += ["", "%s %s" % (text("mail.tip_label", lang=lang), tip)]
    if panel_url:
        lines += ["", text("mail.panel_text", {"url": panel_url}, lang)]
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
                '<b>%s</b> %s</div>' % (e(text("mail.tip_label", lang=lang)), e(tip))) if tip else ""
    button = ('<a href="%s" style="display:inline-block;background:#0f6e78;color:#ffffff;padding:10px 18px;'
              'border-radius:6px;font-weight:600;text-decoration:none;margin-top:16px">%s</a>'
              % (e(panel_url), e(text("mail.panel_link", lang=lang)))) if panel_url else ""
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
    return text("mail.subject", {"machine": machine_name, "title": title}, lang), "\n".join(lines), body


# ---------------- Haftalık rapor ----------------
REPORT_DAYS = 7   # raporun kapsadığı süre


def report_data(db, account_id, now):
    """Haftalık raporun içeriği: açık sorunlar, bu hafta hiç yedek almamış makineler ve iş iş özet
    (bu haftaki başarılı ve başarısız çalışma sayısı, son başarılı yedek). Çalışmalar runs tablosundan (30 gün)."""
    start = (now - timedelta(days=REPORT_DAYS)).isoformat(timespec="seconds")
    machines = db.scalars(select(Machine).where(Machine.account_id == account_id).order_by(Machine.name)).all()
    names = {m.id: m.name for m in machines}
    jobs = db.scalars(select(Job).where(Job.machine_id.in_(list(names))).order_by(Job.id)).all()
    rows, active = [], set()
    for job in jobs:
        runs = db.execute(select(Run.finished, Run.failed).where(Run.job_id == job.id)).all()
        week = [run for run in runs if run.finished and run.finished >= start]
        ok = sum(1 for run in week if not run.failed)
        last = max((run.finished for run in runs if run.finished and not run.failed), default=None)
        if week:
            active.add(job.machine_id)
        rows.append({"machine": names[job.machine_id], "source": job.source, "target": job.target,
                     "type": job.target_type, "ok": ok, "failed": len(week) - ok, "last": last})
    problems = []
    for problem in db.scalars(select(Problem).where(Problem.machine_id.in_(list(names)))
                              .order_by(Problem.opened_at)):
        job = db.get(Job, problem.job_id) if problem.job_id else None
        problems.append({"machine": names[problem.machine_id], "kind": problem.kind, "since": problem.opened_at,
                         "job": job.source if job else None})
    idle = [m.name for m in machines if m.id not in active]
    # Geri dönüşüm klasörü: bu hafta yer açmak için silinen dosyalar (iş başına toplam; servisin log satırlarından)
    by_target = {(job.machine_id, job.target): job for job in jobs}
    cleaned = {}
    for machine_id, params in db.execute(select(Log.machine_id, Log.params).where(
            Log.account_id == account_id, Log.code == "log.recycle_cleaned", Log.time >= start)).all():
        job = by_target.get((machine_id, (params or {}).get("target")))
        if job is None:
            continue
        row = cleaned.setdefault(job.id, {"machine": names[machine_id], "source": job.source, "target": job.target,
                                          "type": job.target_type, "count": 0, "size": 0, "limit": None})
        row["count"] += int((params or {}).get("count") or 0)
        row["size"] += int((params or {}).get("size") or 0)
        row["limit"] = (params or {}).get("limit")
    return {"start": now - timedelta(days=REPORT_DAYS), "end": now, "rows": rows, "problems": problems, "idle": idle,
            "recycle": list(cleaned.values())}


def build_report(company, data, panel_url, lang):
    """Haftalık raporun başlığı, düz metin ve HTML hâli (bildirimlerle aynı görünüm), hesabın dilinde"""
    e = html.escape
    day = text("report.day_format", lang=lang)
    period = text("report.period", {"from": data["start"].strftime(day), "to": data["end"].strftime(day)}, lang)
    title = text("report.title", lang=lang)
    ok = sum(r["ok"] for r in data["rows"])
    failed = sum(r["failed"] for r in data["rows"])
    summary = text("report.summary", {"ok": ok, "failed": failed, "problems": len(data["problems"])}, lang)
    when = lambda value: datetime.fromisoformat(value).strftime(text("mail.date_format", lang=lang))
    problem_lines = ["%s: %s%s (%s)" % (p["machine"], text(mail_title_code(p["kind"]), lang=lang),
                                         " – " + p["job"] if p["job"] else "",
                                         text("report.since", {"date": when(p["since"])}, lang))
                     for p in data["problems"]]
    columns = [text("report.col_" + c, lang=lang) for c in ("machine", "job", "ok", "failed", "last")]
    job_rows = [(r["machine"], "%s → %s" % (r["source"], localize({"target": r["target"], "type": r["type"]}, lang)),
                 r["ok"], r["failed"], when(r["last"]) if r["last"] else text("report.none", lang=lang))
                for r in data["rows"]]
    footer = text("report.footer", lang=lang)

    # Düz metin (e-posta dışındaki kanallar)
    lines = [title, period, "", summary, "", text("report.problems", lang=lang) + ":"]
    lines += ["- " + line for line in problem_lines] or [text("report.no_problems", lang=lang)]
    if data["idle"]:
        lines += ["", text("report.idle", lang=lang) + ": " + ", ".join(data["idle"])]
    recycle_lines = [text("report.recycle_line", {"machine": r["machine"], "source": r["source"], "target": r["target"],
                                                  "count": r["count"], "size": r["size"], "limit": r["limit"]}, lang)
                     for r in data.get("recycle", [])]
    if recycle_lines:
        lines += ["", text("report.recycle", lang=lang) + ":"] + ["- " + line for line in recycle_lines]
    lines += ["", text("report.jobs", lang=lang) + ":"]
    lines += ["- %s | %s | %s: %s, %s: %s | %s: %s" % (m, j, columns[2], o, columns[3], f, columns[4], l)
              for m, j, o, f, l in job_rows] or [text("report.no_jobs", lang=lang)]
    if panel_url:
        lines += ["", text("mail.panel_text", {"url": panel_url}, lang)]
    lines += ["", footer]

    # HTML (e-posta): açık sorunlar en üstte, kırmızı
    cell = 'style="padding:7px 9px;border-top:1px solid #e5e9ed;vertical-align:top;font-size:13px"'
    head = 'style="padding:7px 9px;text-align:left;font-size:12px;color:#5a6875;font-weight:600"'
    section = '<div style="font-weight:700;margin:20px 0 6px">%s</div>'
    if problem_lines:
        problems_html = ('<div style="border:1px solid #f1c2c2;background:#fdf2f2;border-radius:8px;padding:10px 14px;'
                         'color:#9b1c1c">%s</div>' % "<br>".join(e(line) for line in problem_lines))
    else:
        problems_html = '<div style="color:#1f7a3a">%s</div>' % e(text("report.no_problems", lang=lang))
    idle_html = (section % e(text("report.idle", lang=lang)) + '<div style="color:#9a5b00">%s</div>'
                 % e(", ".join(data["idle"]))) if data["idle"] else ""
    if recycle_lines:   # geri dönüşüm klasöründen silinenler (bilgi; sorun değil)
        idle_html += (section % e(text("report.recycle", lang=lang)) + '<div style="color:#16202a">%s</div>'
                      % "<br>".join(e(line) for line in recycle_lines))
    if job_rows:
        table = ('<table style="border-collapse:collapse;width:100%%">'
                 '<tr>%s</tr>%s</table>' % ("".join("<th %s>%s</th>" % (head, e(c)) for c in columns), "".join(
                     "<tr><td %s>%s</td><td %s>%s</td><td %s>%s</td><td %s%s>%s</td><td %s>%s</td></tr>"
                     % (cell, e(m), cell, e(j), cell, o, cell, ' bgcolor="#fdf2f2"' if f else "", f, cell, e(l))
                     for m, j, o, f, l in job_rows)))
    else:
        table = '<div style="color:#5a6875">%s</div>' % e(text("report.no_jobs", lang=lang))
    button = ('<a href="%s" style="display:inline-block;background:#0f6e78;color:#ffffff;padding:10px 18px;'
              'border-radius:6px;font-weight:600;text-decoration:none;margin-top:18px">%s</a>'
              % (e(panel_url), e(text("mail.panel_link", lang=lang)))) if panel_url else ""
    body = (
        '<div style="background:#eef1f4;padding:24px 12px;font-family:Segoe UI,Arial,sans-serif">'
        '<div style="max-width:680px;margin:0 auto;background:#ffffff;border:1px solid #d6dce2;border-radius:10px;overflow:hidden">'
        '<div style="background:%s;color:#ffffff;padding:18px 24px">'
        '<div style="font-size:20px;font-weight:700">%s</div>'
        '<div style="font-size:14px;opacity:.9;margin-top:4px">%s · %s</div></div>'
        '<div style="padding:22px 24px;color:#16202a;font-size:15px;line-height:1.55">%s%s%s%s%s%s%s</div>'
        '<div style="padding:14px 24px;font-size:12px;color:#5a6875;border-top:1px solid #e5e9ed;background:#fafbfc">'
        '%s</div></div></div>'
        % (MAIL_BLUE, e(title), e(company), e(period), e(summary), section % e(text("report.problems", lang=lang)),
           problems_html, idle_html, section % e(text("report.jobs", lang=lang)), table, button, e(footer, quote=False)))
    return text("report.subject", {"company": company}, lang), "\n".join(lines), body


def report_due(settings, now):
    # Haftalık rapor zamanı geldi mi: seçilen gün ve saatin en son geçen hâli, son gönderimden sonraysa
    try:
        hour, minute = (int(part) for part in settings["time"].split(":"))
        weekday = settings["weekday"]
    except (KeyError, ValueError, TypeError, AttributeError):
        return False
    scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0) - timedelta(days=(now.weekday() - weekday) % 7)
    if scheduled > now:
        scheduled -= timedelta(days=7)
    last = settings.get("last_sent")
    return last is None or datetime.fromisoformat(last) < scheduled


def check_reports():
    """Dakikada bir: zamanı gelen haftalık raporları gönderir. Rapor her hafta gider (sorun olmasa da). Gönderilemezse
    API'nin kendi log'una yazılır ve o hafta tekrar denenmez (makineye bağlı olmadığı için makine loglarına yazılmaz)."""
    now = datetime.now()
    with Session() as db, db.begin():
        for rule in db.scalars(select(NotificationRule).where(NotificationRule.kind == "weekly_report")):
            if not rule.channel_ids or not report_due(rule.settings or {}, now):
                continue
            rule.settings = dict(rule.settings, last_sent=now.isoformat(timespec="seconds"))
            verified = verified_channel_ids(db, rule.account_id)
            channel_ids = [c for c in rule.channel_ids if c in verified]
            if not channel_ids:
                continue   # seçili kanalların hiçbiri onaylı değil
            settings = notification_settings()
            if settings is None:
                log.warning("Could not send the weekly report (account %s): the notification system is not set up", rule.account_id)
                continue
            account = db.get(Account, rule.account_id)
            title, plain, body = build_report(account.company or account.username, report_data(db, rule.account_id, now),
                                              settings.get("panel_url"), account_language(db, rule.account_id))
            message = {"owner": notification_owner(rule.account_id), "channel_ids": channel_ids,
                       "title": title, "text": plain, "html": body,
                       "reference": "report-%d:weekly_report" % rule.account_id,
                       "callback_url": settings.get("callback_url")}
            try:
                response = notification_request(settings, "POST", "/messages", json=message)
                if response.status_code != 202:
                    log.warning("The weekly report was not accepted (account %s): HTTP %s", rule.account_id, response.status_code)
            except requests.RequestException as error:
                log.warning("Could not send the weekly report (account %s): %s", rule.account_id, error)


def notification_settings():
    # notification.json: her seferinde okunur (değişince API'yi yeniden başlatmak gerekmesin). Okunamazsa None.
    try:
        with open(NOTIFICATION_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as error:
        log.warning("Could not read notification.json: %s", error)
        return None


def notification_owner(account_id):
    # Bildirim sisteminde kanalların sahibi: hesap (başka projeler de aynı bildirim sistemini kullanabileceği için önekli)
    return "backup-account-%d" % account_id


def notification_request(settings, method, path, **arguments):
    # Bildirim API'sine istek (API anahtarı başlıkta). Ulaşılamazsa requests.RequestException.
    return requests.request(method, settings["url"].rstrip("/") + path, headers={"X-Api-Key": settings["api_key"]},
                            timeout=NOTIFICATION_TIMEOUT, **arguments)


def notification_failed_log(machine_id, account_id, kind, error, db=None):
    # Gönderilemeyen bildirim o makinenin loglarına ERROR satırı olarak yazılır (kod + değerler).
    # error: bildirim sisteminin hata kodu (invalid_channel, auth_failed ...) -> dil dosyasında notification.error.<kod>
    # db: o an açık bir işlem (transaction) varsa log ona eklenir; yoksa (arka plandaki gönderim) yeni oturum açılır
    log.warning("Could not send the notification (%s, %s): %s", machine_id, kind, error)
    if account_id is None:
        return   # makine artık bir hesapta değil: sadece API'nin kendi log'una
    entry = Log(machine_id=machine_id, account_id=account_id, time=datetime.now().isoformat(timespec="milliseconds"),
                level="ERROR", code="log.notification_failed",
                params={"notification": {"code": mail_title_code(kind)}, "error": {"code": "notification.error.%s" % error}})
    if db is not None:
        db.add(entry)
        return
    with Session() as own_db, own_db.begin():
        own_db.add(entry)


def rule_channel_ids(db, account_id, kind):
    # Hesabın bir bildirim kuralının (general, weekly_report) kanalları
    rule = db.get(NotificationRule, (account_id, kind))
    return list(rule.channel_ids or []) if rule is not None else []


def job_channel_ids(db, account_id, machine_id, job_id):
    # Bildirimin gideceği kanallar:
    # - iş bildirimi (job_id): işin kendi kanalları; iş için kanal seçilmemişse hesabın genel kanalları
    # - makine olayı (job_id 0): hesabın genel kanalları; genel kanal seçilmemişse makinenin işlerinin kanalları
    #   (genel kanallardan önceki davranış: bu ayar yapılmamış hesaplarda makine olayları kaybolmasın)
    # Sadece onaylanmış kanallar (onay bekleyenlere gitmez). İşin kendi kanalları seçiliyse ama hiçbiri onaylı değilse
    # genel kanallara geçilmez: kullanıcı bu iş için başka kanallar seçti.
    verified = verified_channel_ids(db, account_id)
    general = [c for c in rule_channel_ids(db, account_id, "general") if c in verified]
    if job_id:
        own = list(db.scalars(select(JobChannel.channel_id).where(JobChannel.job_id == job_id)))
        return [c for c in own if c in verified] if own else general
    if rule_channel_ids(db, account_id, "general"):
        return general
    return [c for c in db.scalars(select(JobChannel.channel_id).distinct().join(Job, Job.id == JobChannel.job_id)
                                  .where(Job.machine_id == machine_id)) if c in verified]


def notify(db, account_id, machine_id, machine_name, kind, details=(), job_id=0, params=None):
    # Bildirim sistemine mesaj: işin (job_id) ya da makine olayının kanallarına (job_channel_ids). Kanal yoksa
    # gönderilmez. İstek arka planda gönderilir: API'nin cevabı bildirim sistemini beklemesin.
    # Bildirim sistemi kabul etmezse ya da ulaşılamazsa makinenin loglarına yazılır, bildirim tekrar denenmez.
    channel_ids = job_channel_ids(db, account_id, machine_id, job_id)
    if not channel_ids:
        return
    settings = notification_settings()
    if settings is None:
        notification_failed_log(machine_id, account_id, kind, "not_configured", db)
        return
    title, plain, body = build_mail(kind, machine_name, list(details), settings.get("panel_url"), params,
                                    account_language(db, account_id))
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


def add_event(db, account_id, machine_id, kind, job=None, params=None, time=None):
    # Genel bakıştaki olay akışına bir satır: cümle değil olayın türü ve değerleri (panel dil dosyasından yazar)
    panel_mark(db, account_id, "overview")
    if kind.startswith("machine_") or kind == "removal_requested":
        panel_mark(db, account_id, "machines")   # makine eklendi / kaldırılıyor / kaldırıldı
    db.add(Event(account_id=account_id, machine_id=machine_id, time=time or datetime.now().isoformat(timespec="seconds"),
                 kind=kind, job=job, params=params or {}))


def open_problem(db, account_id, machine_id, machine_name, kind, job_id, job_text, details, params, service_time=None,
                 send=True):
    # Sorun zaten açıksa hiçbir şey yapma (sorun başına tek bildirim).
    # job_id: sorunun işi (makinenin kendisiyle ilgili sorunda 0); job_text: olay akışı için "kaynak -> hedef"
    # details: bildirim için satırlar; params: panel için değerler (panel cümleyi dil dosyasından kurar)
    # send=False: bildirim gönderilmez (aynı olayın devamı; ilki zaten bildirildi)
    if db.get(Problem, (machine_id, kind, job_id)) is not None:
        return
    db.add(Problem(machine_id=machine_id, kind=kind, job_id=job_id, opened_at=datetime.now().isoformat(timespec="seconds"),
                   params=params, service_time=service_time))
    if send:
        notify(db, account_id, machine_id, machine_name, kind, details, job_id, params)
    add_event(db, account_id, machine_id, "problem", job_text, dict(params, problem=kind))


def close_problem(db, account_id, machine_id, machine_name, kind, job_id, job_text, details, send=True):
    # Sorun açıksa kapat ve "düzeldi" bildirimi gönder (sorunun ne kadar sürdüğüyle)
    problem = db.get(Problem, (machine_id, kind, job_id))
    if problem is None:
        return
    db.delete(problem)
    db.flush()
    seconds = (datetime.now() - datetime.fromisoformat(problem.opened_at)).total_seconds()
    if send:
        notify(db, account_id, machine_id, machine_name, kind + "_ok",
               list(details) + [("mail.row.duration", {"duration": seconds}, False)], job_id)
    add_event(db, account_id, machine_id, "resolved", job_text, {"problem": kind, "seconds": int(seconds)})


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


def check_status(db, machine_id, status):
    # Servisin gönderdiği durumdan sorunları bul: açılan sorun için bildirim, düzelen sorun için bildirim
    machine = db.get(Machine, machine_id)
    account_id, name = machine.account_id, machine.name
    if account_id is None:
        return   # hesaba bağlı olmayan makine için bildirim yok

    close_problem(db, account_id, machine_id, name, "offline", 0, "", [])

    # İşler numarasıyla (id) tanınır. Numarası olmayan ya da bu makinede artık olmayan (silinmiş) iş atlanır:
    # servis işlerin son hâlini API'den alana kadar silinen işi bir süre daha bildirebilir.
    target_types = dict(db.execute(select(Job.id, Job.target_type).where(Job.machine_id == machine_id)).all())
    now = datetime.now()
    for job in status.get("jobs", []):
        job_id = job.get("id")
        if job_id not in target_types:
            continue
        key = job["source"] + " -> " + job["target"]   # olay akışında ve mailde görünen yazı
        # Hedefin yanında türünün adı ve hatanın sebebi: bildirimin dilinde yazılır (localize)
        job_rows = [("mail.row.source", job["source"], True),
                    ("mail.row.target", {"target": job["target"], "type": target_types[job_id]}, True)]
        # Hata servisten kod + değer olarak gelir: bildirimde cümleye çevrilir, panele kod olarak gider
        reason = [("mail.row.reason", {"error": job["last_error"]}, False)] if job.get("last_error") else []
        error = {"error": job["last_error"]} if job.get("last_error") else {}
        result = job.get("last_result")
        state = job.get("state")

        # Çalışma geçmişi: başlayan ve biten her çalışma kaydedilir (Genel bakış)
        health = db.get(JobHealth, job_id)
        if health is None:
            health = JobHealth(job_id=job_id, machine_id=machine_id, first_seen=now.isoformat(timespec="seconds"))
            db.add(health)
        if state == "running" and job.get("last_run") and job["last_run"] != health.last_started:
            health.last_started = job["last_run"]
            add_event(db, account_id, machine_id, "run_started", key, time=job["last_run"])
        # Biten çalışma daha önce kaydedilmediyse kaydedilir (aynı iş + bitiş zamanı bir kere)
        if result and result.get("finished") and db.scalar(
                select(Run.id).where(Run.job_id == job_id, Run.finished == result["finished"])) is None:
            db.add(Run(machine_id=machine_id, job_id=job_id, started=job.get("last_run") or result["finished"],
                       finished=result["finished"], files=result["files"], failed=result["failed"]))
            if result["failed"] == 0:
                add_event(db, account_id, machine_id, "run_ok", key, {"files": result["files"]}, result["finished"])
            elif state != "waiting_retry":
                add_event(db, account_id, machine_id, "run_failed", key,
                          {"files": result["files"], "failed": result["failed"]}, result["finished"])

        # A: tüm denemelerden sonra hatalı dosya kaldı
        if result and result["failed"] > 0 and state not in ("running", "waiting_retry"):
            open_problem(db, account_id, machine_id, name, "job_failed", job_id, key,
                         job_rows + [("mail.row.result", {"text": "problem.job_failed.detail", "params": {
                                         "files": result["files"], "failed": result["failed"]}}, False)]
                         + reason, dict(error, files=result["files"], failed=result["failed"]))
        elif result and result["failed"] == 0:
            close_problem(db, account_id, machine_id, name, "job_failed", job_id, key, job_rows)

        # C: iş başlayamıyor (kaynak/hedef erişilemiyor, token geçersiz).
        # Sorun ancak iş gerçekten başlayınca kapanır: çalışıyorsa ya da son başlama zamanı sorunun açıldığı andan
        # sonraysa (ikisi de servisin saatiyle). İş düzenlenince servis yeni yolu henüz denememiş olabilir; yeni yol
        # daha önce çalışmışsa bile o eski çalışma sorunu kapatmaz.
        if state == "waiting_access":
            open_problem(db, account_id, machine_id, name, "no_access", job_id, key, job_rows + reason, error,
                         status.get("updated"))
        else:
            problem = db.get(Problem, (machine_id, "no_access", job_id))
            if problem and (state == "running" or (job.get("last_run") and job["last_run"] > (problem.service_time or ""))):
                close_problem(db, account_id, machine_id, name, "no_access", job_id, key, job_rows)

        # D: hedef diskte yer kalmadı
        if isinstance(job.get("last_error"), dict) and job["last_error"].get("code") == "error.disk_full":
            open_problem(db, account_id, machine_id, name, "disk_full", job_id, key, job_rows + reason, error)
        else:
            close_problem(db, account_id, machine_id, name, "disk_full", job_id, key, job_rows)

        # F: geri dönüşüm klasöründe silinecek dosya kalmadı ama hedef diskte boş yer hâlâ sınırın altında. Servis bunu
        # her kontrolde bildirir (recycle_low: {"free", "limit"} ya da null). Alan hiç yoksa (eski servis ya da servis
        # açıldığından beri kontrol yapılmadı) sorun olduğu gibi kalır. Normal silmeler bildirim göndermez: loglarda ve
        # haftalık raporda görünür.
        if "recycle_low" in job:
            low = job["recycle_low"]
            if isinstance(low, dict):
                open_problem(db, account_id, machine_id, name, "recycle_low", job_id, key,
                             job_rows + [("mail.row.result", {"text": "problem.recycle_low.detail", "params": {
                                 "free": low.get("free"), "limit": low.get("limit")}}, False)],
                             {"free": low.get("free"), "limit": low.get("limit")})
            else:
                close_problem(db, account_id, machine_id, name, "recycle_low", job_id, key, job_rows)

        # E: iş uzun süredir hiç başarılı olmadı
        if result and result["failed"] == 0 and result["finished"] != health.last_finished:
            health.last_success = now.isoformat(timespec="seconds")
            health.last_finished = result["finished"]
            close_problem(db, account_id, machine_id, name, "no_success", job_id, key, job_rows)
        gap = schedule_gap_days(job.get("schedule", {}))
        limit = timedelta(days=NO_SUCCESS_DAYS if gap <= NO_SUCCESS_DAYS else 2 * gap)
        if now - datetime.fromisoformat(health.last_success or health.first_seen) > limit:
            open_problem(db, account_id, machine_id, name, "no_success", job_id, key,
                         job_rows + reason, {"days": limit.days})


def last_due_time(schedule, last_run, now):
    # İşin en son ne zaman çalışması gerekiyordu (servisin zamanlama kuralıyla aynı). Bilinemiyorsa None.
    # Zamanlama bozuksa (API kontrolünden önce elle girilmiş iş) None: o iş atlanır, diğer işler ve makineler etkilenmez
    try:
        return due_time(schedule, last_run, now)
    except (AttributeError, TypeError, ValueError, KeyError):
        return None


def due_time(schedule, last_run, now):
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


def check_missed(db, machine, status, stopped, now):
    # Servis durdurulmuşken zamanı geçen (10 dakika) her yedek: o işte "kaçan yedek" sorunu. Sadece ilki bildirilir
    # (servis tekrar çalışana kadar diğer yedekler de alınamayacak, bildirim bunu da söyler); diğerleri panelde görünür.
    # Servis tekrar çalışınca hepsi kapanır (save_status) ve kaçan yedekler hemen alınır.
    stopped_at = datetime.fromisoformat(stopped.opened_at)
    last_runs = {job.get("id"): job.get("last_run") for job in (status.status or {}).get("jobs", [])}
    first = db.scalar(select(Problem.job_id).where(Problem.machine_id == machine.id, Problem.kind == "missed")
                      .limit(1)) is None
    for job in db.scalars(select(Job).where(Job.machine_id == machine.id)).all():
        last_run = datetime.fromisoformat(last_runs[job.id]) if last_runs.get(job.id) else None
        due = last_due_time(job.schedule, last_run, now)
        if due is None or due < stopped_at or now - due < OFFLINE_AFTER or (last_run and last_run >= due):
            continue
        open_problem(db, machine.account_id, machine.id, machine.name, "missed", job.id, job.source + " -> " + job.target,
                     [("mail.row.source", job.source, True),
                      ("mail.row.target", {"target": job.target, "type": job.target_type}, True),
                      ("mail.row.due", {"date": due}, False)],
                     {"due": due.isoformat(timespec="minutes")}, send=first)
        first = False


def check_offline():
    # B: bir işin zamanı geldikten 10 dakika sonra makineden hâlâ hiç haber yoksa
    # (işin zamanından beri tek bir durum bile gelmediyse) "ulaşılamıyor".
    # Makine tekrar durum gönderince sorun kapanır (check_status) ve "tekrar çevrimiçi" maili gider.
    now = datetime.now()
    with Session() as db, db.begin():
        machines = db.execute(select(Machine, MachineStatus).join(MachineStatus, MachineStatus.machine_id == Machine.id)
                              .where(Machine.account_id.is_not(None), Machine.removal_requested_at.is_(None))).all()
        for machine, status in machines:
            try:
                check_machine_offline(db, machine, status, now)
            except Exception:
                # Bir makinedeki beklenmedik hata diğer makinelerin (ve hesapların) kontrolünü durdurmasın
                log.exception("The unreachable-machine check failed for machine %s", machine.id)


def check_machine_offline(db, machine, status, now):
    stopped = db.get(Problem, (machine.id, "stopped", 0))
    if stopped is not None:
        check_missed(db, machine, status, stopped, now)   # "ulaşılamıyor" açılmaz; kaçan yedekler işaretlenir
        return
    live, seen = current_status(db, machine.id)   # bellekteki en yeni durum (veritabanındaki birkaç dakika eski olabilir)
    last_seen = datetime.fromisoformat(seen or status.updated_at)
    last_runs = {job.get("id"): job.get("last_run") for job in (live or status.status or {}).get("jobs", [])}
    missed = []
    for job in db.scalars(select(Job).where(Job.machine_id == machine.id)).all():
        last_run = last_runs.get(job.id)
        due = last_due_time(job.schedule, datetime.fromisoformat(last_run) if last_run else None, now)
        if due is not None and last_seen < due and now - due >= OFFLINE_AFTER:
            missed.append((due, job.source, job.target))
    if missed:
        due, source, target = min(missed)   # zamanı ilk geçen iş
        open_problem(db, machine.account_id, machine.id, machine.name, "offline", 0, "", [
            ("mail.row.source", source, True), ("mail.row.target", target, True),
            ("mail.row.due", {"date": due}, False),
            ("mail.row.last_seen", {"date": last_seen}, False)] + update_note(machine.id),
            {"due": due.isoformat(timespec="minutes"), "last_seen": last_seen.isoformat(timespec="minutes")})


# Kaldırılan makineler 45 gün sonra otomatik silinir (cleanup_removed). Panel bu tarihi silme onayında gösterir.
REMOVED_KEEP = timedelta(days=45)


def removed_delete_at(machine):
    if not machine.removed_at:
        return None
    return (datetime.fromisoformat(machine.removed_at) + REMOVED_KEEP).isoformat(timespec="seconds")


def purge_machine(db, machine):
    # Kaldırılmış makineyi tamamen sil: logları, olayları, yedek geçmişi, geri yükleme istekleri (indirilmemiş
    # dosyalarıyla), durumu ve kaydı. "forgotten" makinenin kaydı kalır (sadece listeden düşer): servis makinede kalmış
    # olabilir, bir gün açılırsa kaydı görüp kendini kaldırsın (kaldırınca nasıl kaldırıldığı değişir, sonra o da silinir).
    db.execute(delete(Log).where(Log.machine_id == machine.id))
    db.execute(delete(Event).where(Event.machine_id == machine.id))
    db.execute(delete(Run).where(Run.machine_id == machine.id))
    for request_id in db.scalars(select(RestoreRequest.id).where(RestoreRequest.machine_id == machine.id)).all():
        path = os.path.join(RESTORE_DIR, str(request_id))
        if os.path.exists(path):
            os.remove(path)
    db.execute(delete(RestoreRequest).where(RestoreRequest.machine_id == machine.id))
    db.execute(delete(MachineStatus).where(MachineStatus.machine_id == machine.id))
    with live_lock:
        live_status.pop(machine.id, None)
    if machine.removed_how == "forgotten":
        machine.removed_account_id = None
    else:
        db.delete(machine)


def cleanup_removed():
    # Kaldırılalı 45 günü geçen makineler tamamen silinir (listeden çarpıyla daha önce silinmiş olsa da)
    limit = (datetime.now() - REMOVED_KEEP).isoformat(timespec="seconds")
    with Session() as db, db.begin():
        # (listede olanlar + eski sürümde çarpıyla sadece listeden kaldırılmış olanlar; zaten temizlenmiş "forgotten" hariç)
        old = db.scalars(select(Machine).where(
            Machine.account_id.is_(None), Machine.removed_at <= limit,
            or_(Machine.removed_account_id.is_not(None), Machine.removed_how.is_distinct_from("forgotten")))).all()
        for machine in old:
            purge_machine(db, machine)


def offline_loop():
    while True:
        time.sleep(OFFLINE_CHECK_SECONDS)
        try:
            check_offline()
        except Exception:
            log.exception("The unreachable-machine check failed")
        try:
            check_online()
            check_panel_version()
            check_releases()
        except Exception:
            log.exception("The online / panel version check failed")
        try:
            check_removals()
        except Exception:
            log.exception("The removal check failed")
        try:
            cleanup_removed()
        except Exception:
            log.exception("Could not delete old removed machines")
        try:
            remove_expired()
        except Exception:
            log.exception("Could not delete expired sessions")
        try:
            check_reports()
        except Exception:
            log.exception("The weekly report check failed")
        try:
            cleanup_restore_files()
        except Exception:
            log.exception("Could not delete old restore files")
        try:
            cleanup_audit()
            cleanup_operator_sessions()
        except Exception:
            log.exception("Could not delete old audit entries")


# ---------------- Genel bakış ----------------
OVERVIEW_EVENTS = 100   # genel bakıştaki olay listesinin üst sınırı (son 14 gün)


@app.post("/problems/backups-deleted/ack")
def acknowledge_deletions(body: dict = Body(), account_id: int = Depends(require_confirmed)):
    # Panel (Genel bakış > Sorunlar): "Bilerek sildim". Body {"machine_id", "job_id"}. Silinen yedekler katalogdan
    # çıkar (Geri yükle'de görünmez), sorun bildirimsiz kapanır, olay akışına yazılır. Şifre onayı ister: açık kalmış
    # bir tarayıcıdan biri uyarıyı kapatamasın.
    machine_id, job_id = body.get("machine_id"), body.get("job_id")
    if not isinstance(machine_id, str) or not isinstance(job_id, int):
        raise HTTPException(400, "invalid")
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        if machine is None or machine.account_id != account_id:
            raise HTTPException(404, "machine_not_found")
        rows = db.scalars(select(DeletedCopy).where(DeletedCopy.machine_id == machine_id,
                                                    DeletedCopy.job_id == job_id)).all()
        gone = {(row.target_type, row.target, row.path) for row in rows}
        if job_id:
            job = db.get(Job, job_id)
            owners = [(job.target_type, job.target, db.scalars(select(CatalogRun).where(CatalogRun.job_id == job_id)).all())] \
                if job is not None and job.machine_id == machine_id else []
        else:
            owners = []
        for target_type, target, runs in owners:
            for run in runs:
                changed = {path: entry for path, entry in (run.changed or {}).items()
                           if (target_type, target, copy_path(entry[0], path, entry[1])) not in gone}
                if len(changed) != len(run.changed or {}):
                    run.changed = changed
        for archive in db.scalars(select(JobArchive).where(JobArchive.machine_id == machine_id,
                                                           JobArchive.account_id == account_id)) if not job_id else []:
            runs = []
            for run in archive.runs or []:
                run = dict(run)
                run["changed"] = {path: entry for path, entry in (run.get("changed") or {}).items()
                                  if (archive.target_type, archive.target, copy_path(entry[0], path, entry[1])) not in gone}
                runs.append(run)
            archive.runs = runs
        db.execute(delete(DeletedCopy).where(DeletedCopy.machine_id == machine_id, DeletedCopy.job_id == job_id))
        problem = db.get(Problem, (machine_id, "backups_deleted", job_id))
        job_text = ""
        if problem is not None:
            job_text = (problem.params or {}).get("job", "")
            db.delete(problem)
        add_event(db, account_id, machine_id, "deletions_acknowledged", job_text, {"count": len(rows)})
    return {"acknowledged": len(rows)}


LOCAL_WATCH_STALE = 180   # servis bu kadar saniyedir durum göndermediyse yerel izleme "durdu" sayılır


def local_watch_state(db, machine_id, target, now):
    """Yerel hedefin izleme durumu: live (anlık), periodic (ağ klasörü: 6 saatte bir ve her yedekten önce),
    unreachable (hedefe ulaşılamıyor), down (servis haber vermiyor ya da izleme yapamayan eski sürüm)"""
    status, seen = current_status(db, machine_id)
    state = ((status or {}).get("watch") or {}).get(target)
    try:
        fresh = seen is not None and (now - datetime.fromisoformat(seen)).total_seconds() < LOCAL_WATCH_STALE
    except (TypeError, ValueError):
        fresh = False
    if not fresh or not isinstance(state, dict) or state.get("mode") not in ("live", "periodic", "unreachable"):
        return {"mode": "down", "checked_at": None}
    return {"mode": state["mode"], "checked_at": state.get("checked_at")}


@app.get("/overview")
def overview(account_id: int = Depends(require_login)):
    # Panel: açık sorunlar, son 14 günün çalışmaları ve olayları (olaylar en yeni önce, en fazla OVERVIEW_EVENTS tane).
    # "now": API'nin saati; panel "son haber" ve grafiği buna göre hesaplar.
    now = datetime.now()
    since = (now - timedelta(days=14)).strftime("%Y-%m-%dT00:00:00")
    with Session() as db:
        problems = db.execute(
            select(Problem, Machine.name, Job).join(Machine, Machine.id == Problem.machine_id)
            .outerjoin(Job, Job.id == Problem.job_id)
            .where(Machine.account_id == account_id).order_by(Problem.opened_at)).all()
        runs = db.scalars(select(Run).where(Run.machine_id.in_(own_machines(account_id)), Run.finished >= since)
                          .order_by(Run.finished)).all()
        events = db.execute(
            select(Event, Machine.name).outerjoin(Machine, Machine.id == Event.machine_id)
            .where(Event.account_id == account_id, Event.time >= since)
            .order_by(Event.time.desc(), Event.id.desc()).limit(OVERVIEW_EVENTS)).all()
        # Silinme izleyicisi: şirketin bulut hesaplarından bulut işi (ya da arşivi) olanlar
        watched = set(db.scalars(select(Job.target_type).where(Job.machine_id.in_(own_machines(account_id)))))
        watch = [{"kind": w.kind, "status": w.status, "checked_at": w.checked_at, "error": w.error}
                 for w in db.scalars(select(WatchState).where(WatchState.account_id == account_id))
                 if w.kind in watched]
        missing = sorted(set(cloud.cloud_kinds()) & watched - {w["kind"] for w in watch})
        watch += [{"kind": kind, "status": None, "checked_at": None, "error": None} for kind in missing]
        # Yerel hedeflerde silinme: servis izler, durumunu 5 saniyede bir gönderir (status.watch)
        local = {}
        for p, _, job in problems:
            if p.kind == "backups_deleted" and (p.params or {}).get("type") == "local":
                local[(p.machine_id, p.job_id)] = local_watch_state(db, p.machine_id, (p.params or {}).get("target"),
                                                                    now)
    return {
        "watch": watch,
        "now": now.isoformat(timespec="seconds"),
        # job: işin şu anki "kaynak -> hedef" yazısı (makinenin kendisiyle ilgili sorunda boş)
        "problems": [{"machine_id": p.machine_id, "machine_name": name, "kind": p.kind, "job_id": p.job_id,
                      "job": job.source + " -> " + job.target if job else "", "opened_at": p.opened_at,
                      "params": p.params or {}, **({"watch": local[(p.machine_id, p.job_id)]}
                                                   if (p.machine_id, p.job_id) in local else {})}
                     for p, name, job in problems],
        "runs": [{"machine_id": r.machine_id, "job_id": r.job_id, "started": r.started, "finished": r.finished,
                  "files": r.files, "failed": r.failed} for r in runs],
        "events": [{"machine_id": e.machine_id, "machine_name": name, "time": e.time, "kind": e.kind, "job": e.job,
                    "params": e.params or {}} for e, name in events],
    }


# ---------------- Ayarlar ----------------
def code_commit():
    # Sunucudaki kodun Git commit numarası (panelde şirket adının yanında görünür; hangi kodun çekildiği anlaşılsın).
    # .git klasöründen okunur (git programı çalıştırılmaz); her istekte okunduğu için pull sonrası hemen günceldir.
    git_dir = os.path.join(ROOT_DIR, ".git")
    try:
        with open(os.path.join(git_dir, "HEAD"), encoding="utf-8") as f:
            head = f.read().strip()
        if head.startswith("ref: "):
            ref = head[5:]
            ref_file = os.path.join(git_dir, *ref.split("/"))
            if os.path.isfile(ref_file):
                with open(ref_file, encoding="utf-8") as f:
                    head = f.read().strip()
            else:   # eski dallar packed-refs dosyasında tutulur: "<numara> refs/heads/master"
                with open(os.path.join(git_dir, "packed-refs"), encoding="utf-8") as f:
                    head = next((line.split()[0] for line in f if line.rstrip().endswith(" " + ref)), "")
    except OSError:
        return None
    return head[:7] if re.fullmatch(r"[0-9a-f]{40}", head) else None


@app.get("/account")
def get_account(account_id: int = Depends(require_login)):
    # Panel: hesabın bilgileri
    with Session() as db:
        account = db.get(Account, account_id)
        now = utc_text(now_utc())
        sessions = db.scalar(select(func.count()).select_from(LoginSession).where(
            LoginSession.account_id == account_id, LoginSession.last_seen >= utc_text(now_utc() - SESSION_IDLE)))
        devices = db.scalar(select(func.count()).select_from(TrustedDevice).where(
            TrustedDevice.account_id == account_id, TrustedDevice.expires_at > now))
        return {"username": account.username, "company": account.company, "email": account.email,
                "email_verified": bool(account.email_verified_at), "created_at": account.created_at,
                "sessions": sessions, "trusted_devices": devices, "language": account_language(db, account_id),
                "commit": code_commit(), "totp": bool(account.totp_secret),
                "recovery_left": len(json.loads(account.recovery_codes or "[]")) if account.totp_secret else None}


@app.put("/account/language")
def set_language(body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"language": "tr"} -> panelin ve bu hesaba giden e-postaların dili
    code = body.get("language")
    if code not in languages():
        raise HTTPException(400, "invalid_language")
    with Session() as db, db.begin():
        db.get(Account, account_id).language = code
    return {"language": code}


@app.post("/account/confirm")
def confirm_password(body: dict = Body(), session: Optional[str] = Cookie(None)):
    # Panel: Body {"password"}. Doğruysa bu oturum 10 dakika kritik işlemleri yapabilir. Yanlış denemeler şifre
    # değiştirmedeki gibi sayılır (10 dakikada 5 yanlış -> 10 dakika engel).
    account_id = require_login(session)
    check_current_password(account_id, body.get("password"), "wrong_password")
    with Session() as db, db.begin():
        db.get(LoginSession, token_hash(session)).confirmed_at = utc_text(now_utc())
    return {"confirmed": True}


@app.post("/account/totp/setup")
def totp_setup(account_id: int = Depends(require_confirmed)):
    # Panel: iki adımlı girişi kurmaya başla -> yeni anahtar (henüz açılmadı; ilk kod doğrulanınca açılır)
    secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
    with Session() as db, db.begin():
        account = db.get(Account, account_id)
        account.totp_pending = cloud.seal({"secret": secret})
        label = urllib.parse.quote("%s:%s" % (TOTP_ISSUER, account.username))
    uri = "otpauth://totp/%s?secret=%s&issuer=%s&digits=%d&period=%d" % (label, secret, TOTP_ISSUER, TOTP_DIGITS, TOTP_STEP)
    return {"secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "uri": uri, "qr": totp_qr(uri)}


@app.post("/account/totp/enable")
def totp_enable(request: Request, body: dict = Body(), account_id: int = Depends(require_confirmed),
                session: Optional[str] = Cookie(None)):
    # Panel: Body {"code"} -> uygulamanın ilk kodu doğruysa iki adımlı giriş açılır; kurtarma kodları bir kez döner.
    # Hatırlanan tarayıcılar unutulur ve diğer oturumlar kapanır: her yerde bir sonraki girişte kod sorulsun.
    with Session() as db, db.begin():
        account = db.get(Account, account_id)
        if not account.totp_pending:
            raise HTTPException(400, "totp_not_started")
        secret = cloud.unseal(account.totp_pending)["secret"]
        step = totp_match(secret, body.get("code"))
        if step is None:
            raise HTTPException(400, "totp_wrong")
        account.totp_secret, account.totp_pending = account.totp_pending, None
        account.totp_enabled_at, account.totp_last_step = utc_text(now_utc()), step
        codes = new_recovery_codes(account)
        db.execute(delete(TrustedDevice).where(TrustedDevice.account_id == account_id))
        db.execute(delete(LoginSession).where(LoginSession.account_id == account_id,
                                              LoginSession.token_hash != token_hash(session)))
        audit("totp_enabled", account_id, db=db)
    panel_recheck(account_id)   # diğer oturumların panelleri hemen kapanır
    return {"enabled": True, "recovery_codes": codes}


@app.post("/account/totp/disable")
def totp_disable(body: dict = Body(), account_id: int = Depends(require_confirmed)):
    # Panel: Body {"code"} (uygulamanın kodu ya da bir kurtarma kodu) -> iki adımlı giriş kapanır (e-posta koduna döner)
    with Session() as db, db.begin():
        account = db.get(Account, account_id)
        if not account.totp_secret:
            return {"enabled": False}
        if not check_second_factor(account, body.get("code")):
            raise HTTPException(400, "totp_wrong")
        account.totp_secret = account.totp_pending = account.totp_enabled_at = account.recovery_codes = None
        account.totp_last_step = None
        db.execute(delete(TrustedDevice).where(TrustedDevice.account_id == account_id))
        audit("totp_disabled", account_id, risky=True, db=db)
    return {"enabled": False}


@app.post("/account/totp/recovery-codes")
def totp_new_recovery_codes(body: dict = Body(), account_id: int = Depends(require_confirmed)):
    # Panel: Body {"code"} (uygulamanın kodu) -> eski kurtarma kodları geçersiz olur, 10 yenisi bir kez döner
    with Session() as db, db.begin():
        account = db.get(Account, account_id)
        if not account.totp_secret:
            raise HTTPException(400, "totp_not_enabled")
        if not check_second_factor(account, body.get("code")):
            raise HTTPException(400, "totp_wrong")
        audit("recovery_codes_new", account_id, db=db)
        return {"recovery_codes": new_recovery_codes(account)}


def check_current_password(account_id, password, wrong_code):
    # Hesabın şifresi bu mu? Yanlışsa sayılır: 10 dakikada 5 yanlış -> 10 dakika 429
    now = datetime.now()
    if PASSWORD_BLOCKED.get(account_id, now) > now:
        raise blocked(PASSWORD_BLOCKED[account_id], now)
    if not isinstance(password, str):
        raise HTTPException(400, "password_not_text")
    with Session() as db:
        account = db.get(Account, account_id)
    if not hmac.compare_digest(password_hash(password, account.salt, account.iterations), account.hash):
        fails = [t for t in PASSWORD_FAILS.get(account_id, []) if now - t < LOGIN_FAIL_WINDOW] + [now]
        if len(fails) >= LOGIN_MAX_FAILS:
            PASSWORD_BLOCKED[account_id] = now + LOGIN_BLOCK
            PASSWORD_FAILS[account_id] = []
            raise blocked(PASSWORD_BLOCKED[account_id], now)
        PASSWORD_FAILS[account_id] = fails
        raise wrong(wrong_code, LOGIN_MAX_FAILS - len(fails))
    PASSWORD_FAILS.pop(account_id, None)   # doğru şifre: sayaç sıfırlanır


@app.put("/account/password")
def change_password(body: dict = Body(), session: Optional[str] = Cookie(None)):
    # Panel: Body {"current", "new"}. Mevcut şifre doğru olmalı; yeni şifre en az 8 karakter.
    # Başarılı olursa bu hesabın diğer açık oturumları kapatılır (bu oturum açık kalır).
    account_id = require_login(session)
    current, new = body.get("current"), body.get("new")
    if not isinstance(current, str) or not isinstance(new, str):
        raise HTTPException(400, "password_not_text")
    check_current_password(account_id, current, "wrong_current_password")
    with Session() as db, db.begin():
        account = db.get(Account, account_id)
        if len(new) < PASSWORD_MIN_LENGTH:
            raise HTTPException(400, "new_password_too_short")
        for name, value in new_password_fields(new).items():
            setattr(account, name, value)
        # Bu hesabın diğer oturumları kapanır (bu oturum açık kalır)
        db.execute(delete(LoginSession).where(LoginSession.account_id == account_id,
                                              LoginSession.token_hash != token_hash(session)))
        audit("password_changed", account_id, risky=True, db=db)
    panel_recheck(account_id)   # diğer oturumların panelleri hemen kapanır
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


# ---------------- Bildirim kanalı onayı ----------------
# Her kanal (türü ne olursa olsun) adresine gönderilen 6 haneli kodla onaylanır; onaylanmamış kanala bildirim gitmez.
# Kanal eklenince ya da türü/adresi değişince kod gider. Kod 15 dakika geçerli, en fazla 5 yanlış deneme; tekrar gönderme
# en erken 60 saniye sonra (giriş kodlarıyla aynı kurallar).
def channel_code_hash(channel_id, code):
    return hashlib.sha256((channel_id + ":" + code).encode("utf-8")).hexdigest()


def verified_channel_ids(db, account_id):
    # Bu hesabın onaylanmış kanalları
    return set(db.scalars(select(ChannelCheck.channel_id).where(ChannelCheck.account_id == account_id,
                                                                ChannelCheck.verified_at.is_not(None))))


def own_channel(account_id, channel_id):
    # Kanal bu hesabın mı (bildirim sisteminden): kanal ya da 404
    for channel in notification_proxy("GET", "/channels", params={"owner": notification_owner(account_id)}):
        if channel["id"] == channel_id:
            return channel
    raise HTTPException(404, "channel_not_found")


def send_channel_code(account_id, channel):
    # Kanalın adresine yeni bir onay kodu gönderir ve kaydeder (onay sıfırlanır). Gönderilemezse 503 code_not_sent:
    # kanal yine de durur, panelden "Kodu tekrar gönder" ile denenir.
    settings = notification_settings()
    if settings is None:
        raise HTTPException(503, "not_configured")
    code = "%06d" % secrets.randbelow(1_000_000)
    now = now_utc()
    with Session() as db, db.begin():
        lang = account_language(db, account_id)
        row = db.get(ChannelCheck, channel["id"]) or ChannelCheck(channel_id=channel["id"], account_id=account_id)
        row.type, row.address, row.verified_at = channel["type"], channel["address"], None
        row.code_hash, row.attempts = channel_code_hash(channel["id"], code), 0
        row.sent_at, row.expires_at = utc_text(now), utc_text(now + CODE_LIFETIME)
        db.merge(row)
    values = {"code": code, "name": channel.get("name") or channel["address"]}
    title = text("channel.code.subject", values, lang)
    intro = text("channel.code.intro", values, lang)
    note = text("channel.code.note", values, lang)
    plain = "\n".join([intro, "", code[:3] + " " + code[3:], "", note])
    e = html.escape
    body = (
        '<div style="background:#eef1f4;padding:24px 12px;font-family:Segoe UI,Arial,sans-serif">'
        '<div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #d6dce2;border-radius:10px;'
        'padding:24px;color:#16202a;font-size:15px;line-height:1.55">%s'
        '<div style="font-family:Consolas,monospace;font-size:32px;letter-spacing:8px;margin:16px 0">%s %s</div>'
        '<div style="font-size:13px;color:#5a6875">%s</div></div></div>'
        % (e(intro).replace("\n", "<br>"), code[:3], code[3:], e(note).replace("\n", "<br>")))
    message = {"owner": "backup-system", "to": {"type": channel["type"], "address": channel["address"]},
               "title": title, "text": plain, "html": body}
    try:
        response = notification_request(settings, "POST", "/messages", json=message)
    except requests.RequestException:
        raise HTTPException(503, "code_not_sent")
    if response.status_code != 202:
        log.warning("Could not send the channel verification code: %s %s", response.status_code, response.text[:200])
        raise HTTPException(503, "code_not_sent")


@app.get("/notification/channels")
def get_notification_channels(account_id: int = Depends(require_login)):
    # Panel: bu hesabın kanalları; verified: onaylandı mı, code_sent: geçerli bir onay kodu gönderilmiş mi
    channels = notification_proxy("GET", "/channels", params={"owner": notification_owner(account_id)})
    now = utc_text(now_utc())
    with Session() as db:
        checks = {row.channel_id: row for row in db.scalars(select(ChannelCheck).where(ChannelCheck.account_id == account_id))}
    for channel in channels:
        row = checks.get(channel["id"])
        # Adres bildirim sisteminde değişmişse (eski onay o adresin değildi) onaylı sayılmaz
        same = row is not None and (row.type, row.address) == (channel["type"], channel["address"])
        channel["verified"] = bool(same and row.verified_at)
        channel["code_sent"] = bool(same and not row.verified_at and row.expires_at and row.expires_at > now)
    return channels


@app.post("/notification/channels", status_code=201)
def add_notification_channel(body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"type", "address", "name"} -> yeni kanal ({"id", "code_sent"}); adrese onay kodu gider
    result = notification_proxy("POST", "/channels", json={"owner": notification_owner(account_id),
                                                           "type": body.get("type"), "address": body.get("address"),
                                                           "name": body.get("name") or ""})
    channel = {"id": result["id"], "type": body.get("type"), "address": body.get("address"), "name": body.get("name") or ""}
    audit("channel_added", account_id, type=str(body.get("type"))[:20], name=str(body.get("name") or "")[:60] or None)
    try:
        send_channel_code(account_id, channel)
        result["code_sent"] = True
    except HTTPException:
        result["code_sent"] = False   # kanal eklendi; kod panelden tekrar gönderilebilir
    return result


@app.put("/notification/channels/{channel_id}")
def update_notification_channel(channel_id: str, body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"type", "address", "name"}. Türü ya da adresi değiştiyse onay sıfırlanır, yeni adrese kod gider.
    before = dict(own_channel(account_id, channel_id))
    result = notification_proxy("PUT", "/channels/" + channel_id, params={"owner": notification_owner(account_id)},
                                json={"type": body.get("type"), "address": body.get("address"),
                                      "name": body.get("name") or ""})
    if (before["type"], before["address"]) != (body.get("type"), body.get("address")):
        try:
            send_channel_code(account_id, {"id": channel_id, "type": body.get("type"), "address": body.get("address"),
                                           "name": body.get("name") or ""})
        except HTTPException:
            pass   # onay sıfırlanmadıysa bile adres değiştiği için GET onaylı saymaz; kod panelden tekrar gönderilir
    return result


@app.post("/notification/channels/{channel_id}/send-code")
def resend_channel_code(channel_id: str, account_id: int = Depends(require_login)):
    # Panel: "Kodu tekrar gönder" (ya da bu özellikten önce eklenmiş kanal için ilk kod). En erken 60 saniyede bir.
    channel = own_channel(account_id, channel_id)
    with Session() as db:
        row = db.get(ChannelCheck, channel_id)
        if row is not None and row.account_id == account_id and row.sent_at and not row.verified_at:
            allowed = datetime.fromisoformat(row.sent_at) + timedelta(seconds=CODE_RESEND_AFTER)
            if now_utc() < allowed:
                raise HTTPException(429, "code_wait")
    send_channel_code(account_id, channel)
    return {"sent": True}


@app.post("/notification/channels/{channel_id}/verify")
def verify_channel(channel_id: str, body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"code"} -> kanal onaylanır. Yanlış kod: 400 code_wrong (kalan deneme), süresi dolmuş: code_expired,
    # 5 yanlış denemeden sonra: code_too_many (yeni kod gerekir)
    code = re.sub(r"\D", "", str(body.get("code") or ""))
    left = None
    with Session() as db, db.begin():
        row = db.get(ChannelCheck, channel_id)
        if row is None or row.account_id != account_id or not row.code_hash:
            raise HTTPException(400, "code_expired")
        if row.verified_at:
            return {"verified": True}
        if row.attempts >= CODE_MAX_ATTEMPTS:
            raise HTTPException(400, "code_too_many")
        if row.expires_at <= utc_text(now_utc()):
            raise HTTPException(400, "code_expired")
        if hmac.compare_digest(channel_code_hash(channel_id, code), row.code_hash):
            row.verified_at, row.code_hash = utc_text(now_utc()), None
        else:
            row.attempts += 1
            left = CODE_MAX_ATTEMPTS - row.attempts
    # Hata, yanlış deneme veritabanına yazıldıktan sonra (işlemin içinde fırlatılırsa deneme sayısı da geri alınır)
    if left is not None:
        raise HTTPException(400, "code_wrong" if left > 0 else "code_too_many")
    return {"verified": True}


@app.delete("/notification/channels/{channel_id}")
def delete_notification_channel(channel_id: str, account_id: int = Depends(require_login)):
    # Panel: kanalı sil; bu hesabın işlerinden ve kurallarından da çıkarılır, onay kaydı silinir
    result = notification_proxy("DELETE", "/channels/" + channel_id, params={"owner": notification_owner(account_id)})
    audit("channel_deleted", account_id)
    with Session() as db, db.begin():
        db.execute(delete(JobChannel).where(
            JobChannel.channel_id == channel_id,
            JobChannel.job_id.in_(select(Job.id).where(Job.machine_id.in_(own_machines(account_id))))))
        db.execute(delete(ChannelCheck).where(ChannelCheck.channel_id == channel_id, ChannelCheck.account_id == account_id))
        # Genel bildirim kurallarından da çıkar
        for rule in db.scalars(select(NotificationRule).where(NotificationRule.account_id == account_id)):
            if channel_id in (rule.channel_ids or []):
                rule.channel_ids = [c for c in rule.channel_ids if c != channel_id]
    return result


# ---------------- Bildirim kuralları (Ayarlar > Notifications) ----------------
# general: makine olayları ve kendi kanalı seçilmemiş işler; weekly_report: haftalık rapor (gün, saat, kanallar)
RULE_KINDS = ("general", "weekly_report")
REPORT_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")   # "09:00"


@app.get("/notification/rules")
def get_notification_rules(account_id: int = Depends(require_login)):
    # Panel: {"general": {"channel_ids"}, "weekly_report": {"channel_ids", "weekday", "time"}}
    # (raporun ne zaman gönderildiği panele gitmez)
    with Session() as db:
        rules = {rule.kind: rule for rule in db.scalars(select(NotificationRule)
                                                        .where(NotificationRule.account_id == account_id))}
    answer = {}
    for kind in RULE_KINDS:
        rule = rules.get(kind)
        settings = dict(rule.settings or {}) if rule else {}
        settings.pop("last_sent", None)
        answer[kind] = dict(settings, channel_ids=list(rule.channel_ids or []) if rule else [])
    answer["weekly_report"].setdefault("weekday", 0)
    answer["weekly_report"].setdefault("time", "09:00")
    return answer


@app.put("/notification/rules/{kind}")
def put_notification_rule(kind: str, body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"channel_ids"} (weekly_report'ta ayrıca "weekday" 0-6, "time" "SS:DD").
    # Haftalık raporda kayıt anı "son gönderim" sayılır: ayarlanan saat bugün geçmişse ilk rapor gelecek hafta gider.
    if kind not in RULE_KINDS:
        raise HTTPException(404, "rule_not_found")
    channel_ids = body.get("channel_ids")
    check_channel_ids(account_id, channel_ids)
    settings = None
    if kind == "weekly_report":
        weekday, at = body.get("weekday"), body.get("time")
        if (not isinstance(weekday, int) or isinstance(weekday, bool) or not 0 <= weekday <= 6
                or not isinstance(at, str) or not REPORT_TIME.match(at)):
            raise HTTPException(400, "bad_report_time")
        settings = {"weekday": weekday, "time": at, "last_sent": datetime.now().isoformat(timespec="seconds")}
    with Session() as db, db.begin():
        rule = db.get(NotificationRule, (account_id, kind))
        if rule is None:
            rule = NotificationRule(account_id=account_id, kind=kind)
            db.add(rule)
        rule.channel_ids = list(dict.fromkeys(channel_ids))
        rule.settings = settings
    return {"saved": True}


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
        with Session() as db:
            machine = db.get(Machine, machine_id)
        notification_failed_log(machine_id, machine.account_id if machine else None, kind, result.get("error") or "unknown")
    return {"received": True}

# ---------------- Yönetim paneli (sistemin sahibi için; sadece izleme) ----------------
# Adres: /admin/ (sayfa) ve /admin/api/... (veriler). İnternete kapalı: sadece sunucunun içinden açılır.
# Kullanım (kendi bilgisayarında): ssh -N -L 8480:127.0.0.1:8001 kullanıcı@sunucu, sonra http://localhost:8480/admin/
# - nginx /admin'i dışarıya 404 döndürür; API de ayrıca bakar (admin_gate): istek nginx'ten geldiyse IP'si gerçek IP
#   ve X-Forwarded-For başlığı vardır, SSH tünelinden gelen istekte IP 127.0.0.1 ve başlık yoktur.
# - Hesaplar şirket hesaplarından ayrı (operators), sadece create_admin.py ile açılır; her girişte şifre + doğrulama
#   uygulamasının kodu. Oturum 30 dakika kullanılmazsa, her durumda 12 saat sonra kapanır.
# - Hiçbir şey değiştirmez; dosya adları, yedek şifreleri, bulut token'ları gösterilmez. Girişler "kim ne yaptı"ya yazılır.
import shutil
import subprocess

from models import DATABASE_URL, DB_PATH

ADMIN_WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "admin_web")
ADMIN_COOKIE = "bykup_admin"
ADMIN_IDLE = timedelta(minutes=30)
ADMIN_MAX_AGE = timedelta(hours=12)
ADMIN_FAILS = {}     # (IP, kullanıcı adı) -> yanlış denemelerin zamanları
ADMIN_BLOCKED = {}   # (IP, kullanıcı adı) -> engelin biteceği zaman
ADMIN_BLOCK = timedelta(minutes=15)
API_STARTED = time.time()


def admin_gate(request: Request):
    # Sadece SSH tünelinden (sunucunun içinden, nginx'ten geçmeden) gelen istekler. Değilse adres yokmuş gibi 404.
    if (request.client is None or request.client.host != "127.0.0.1"
            or "x-forwarded-for" in request.headers or "x-real-ip" in request.headers):
        raise HTTPException(404, "not_found")


def require_operator(request: Request, bykup_admin: Optional[str] = Cookie(None)):
    admin_gate(request)
    if not bykup_admin:
        raise HTTPException(401, "login_required")
    now = now_utc()
    with Session() as db, db.begin():
        row = db.get(OperatorSession, token_hash(bykup_admin))
        if (row is None or datetime.fromisoformat(row.last_seen) < now - ADMIN_IDLE
                or datetime.fromisoformat(row.created_at) < now - ADMIN_MAX_AGE):
            raise HTTPException(401, "login_required")
        row.last_seen = utc_text(now)
        operator = db.get(Operator, row.operator_id)
        return operator.username


def cleanup_operator_sessions():
    with Session() as db, db.begin():
        db.execute(delete(OperatorSession).where(OperatorSession.last_seen < utc_text(now_utc() - ADMIN_IDLE)))


@app.get("/admin", include_in_schema=False)
def admin_redirect(request: Request):
    admin_gate(request)
    return RedirectResponse("/admin/")


@app.get("/admin/", include_in_schema=False)
def admin_page(request: Request):
    admin_gate(request)
    return FileResponse(os.path.join(ADMIN_WEB_DIR, "index.html"), headers={"Cache-Control": "no-store"})


@app.get("/admin/{name}", include_in_schema=False)
def admin_file(name: str, request: Request):
    admin_gate(request)
    if name not in ("admin.js", "admin.css"):
        raise HTTPException(404, "not_found")
    return FileResponse(os.path.join(ADMIN_WEB_DIR, name), headers={"Cache-Control": "no-store"})


@app.post("/admin/api/login")
def admin_login(request: Request, response: Response, body: dict = Body()):
    # Body {"username", "password", "code"}: üçü de doğru olmalı. Aynı IP'den aynı ada 15 dakikada 5 yanlış -> 15 dakika.
    admin_gate(request)
    username = str(body.get("username") or "")[:64]
    key = (request.client.host, username)
    now = datetime.now()
    if ADMIN_BLOCKED.get(key, now) > now:
        raise blocked(ADMIN_BLOCKED[key], now)
    password = str(body.get("password") or "")
    with Session() as db, db.begin():
        operator = db.scalar(select(Operator).where(Operator.username == username))
        ok = False
        if operator is None:
            hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes(16), PASSWORD_ITERATIONS)
        elif hmac.compare_digest(password_hash(password, operator.salt, operator.iterations), operator.hash):
            step = totp_match(cloud.unseal(operator.totp_secret)["secret"], body.get("code"), operator.totp_last_step)
            if step is not None:
                operator.totp_last_step, operator.last_login_at, ok = step, datetime.now().isoformat(timespec="seconds"), True
        if ok:
            token = secrets.token_urlsafe(32)
            db.add(OperatorSession(token_hash=token_hash(token), operator_id=operator.id,
                                   created_at=utc_text(now_utc()), last_seen=utc_text(now_utc())))
            audit("admin_login", operator=username, actor=username, db=db)
    if not ok:
        fails = [t for t in ADMIN_FAILS.get(key, []) if now - t < ADMIN_BLOCK] + [now]
        audit("admin_login_failed", risky=True, operator=username, actor=username)
        if len(fails) >= LOGIN_MAX_FAILS:
            ADMIN_BLOCKED[key], ADMIN_FAILS[key] = now + ADMIN_BLOCK, []
            raise blocked(ADMIN_BLOCKED[key], now)
        ADMIN_FAILS[key] = fails
        raise wrong("wrong_credentials", LOGIN_MAX_FAILS - len(fails), 401)
    ADMIN_FAILS.pop(key, None)
    response.set_cookie(ADMIN_COOKIE, token, httponly=True, samesite="strict", path="/admin")
    return {"ok": True}


@app.post("/admin/api/logout")
def admin_logout(request: Request, response: Response, bykup_admin: Optional[str] = Cookie(None)):
    admin_gate(request)
    if bykup_admin:
        with Session() as db, db.begin():
            row = db.get(OperatorSession, token_hash(bykup_admin))
            if row is not None:
                operator = db.get(Operator, row.operator_id)
                db.delete(row)
                audit("admin_logout", operator=operator.username, actor=operator.username, db=db)
    response.delete_cookie(ADMIN_COOKIE, path="/admin")
    return {"ok": True}


@app.get("/admin/api/me")
def admin_me(operator: str = Depends(require_operator)):
    return {"username": operator}


def admin_machine_rows(db, account_id=None):
    # Makinelerin listesi (hesaptaki, kaldırılmamış): ad, şirket, sistem, servis sürümü, bağlı mı, son görülme,
    # iş sayısı, son çalışma ve sonucu
    query = select(Machine, Account).join(Account, Account.id == Machine.account_id)
    if account_id is not None:
        query = query.where(Machine.account_id == account_id)
    rows = db.execute(query.order_by(Account.company, Machine.name)).all()
    ids = [machine.id for machine, _ in rows]
    jobs = dict(db.execute(select(Job.machine_id, func.count(Job.id)).where(Job.machine_id.in_(ids))
                           .group_by(Job.machine_id)).all())
    last_runs = {}
    for machine_id, finished, failed in db.execute(
            select(Run.machine_id, Run.finished, Run.failed).where(Run.machine_id.in_(ids)).order_by(Run.finished)):
        last_runs[machine_id] = (finished, failed)
    problems = dict(db.execute(select(Problem.machine_id, func.count()).where(Problem.machine_id.in_(ids))
                               .group_by(Problem.machine_id)).all())
    stored = {row.machine_id: row for row in db.scalars(select(MachineStatus).where(MachineStatus.machine_id.in_(ids)))}
    with live_lock:
        fresh = {machine_id: live_status.get(machine_id) for machine_id in ids}
    result = []
    for machine, account in rows:
        entry = fresh.get(machine.id)
        status = entry["status"] if entry else (stored[machine.id].status if machine.id in stored else None)
        seen = entry["updated_at"] if entry else (stored[machine.id].updated_at if machine.id in stored else None)
        status = status if isinstance(status, dict) else {}
        run = last_runs.get(machine.id)
        versions = current_status_version(machine.id) or {}
        result.append({
            "id": machine.id, "name": machine.name, "account_id": account.id,
            "company": account.company or account.username, "system": status.get("system") or status.get("os"),
            "os": "windows" if "windows" in str(status.get("os", "")).lower() else ("linux" if status else None),
            "version": status.get("version"), "latest": versions.get("latest"),
            "manual": bool(status.get("version")) and "update" not in (status.get("features") or []),
            "online": is_online(machine.id), "seen": seen, "shutdown_at": machine.shutdown_at,
            "removing": bool(machine.removal_requested_at), "jobs": jobs.get(machine.id, 0),
            "problems": problems.get(machine.id, 0),
            "last_run": run[0] if run else None, "last_failed": bool(run and run[1]),
            **update_progress(machine.id)})
    return result


def admin_company_rows(db):
    accounts = db.scalars(select(Account).where(Account.email_verified_at.is_not(None))
                          .order_by(Account.created_at)).all()
    machines = {}
    for row in admin_machine_rows(db):
        machines.setdefault(row["account_id"], []).append(row)
    jobs = dict(db.execute(select(Machine.account_id, func.count(Job.id)).join(Job, Job.machine_id == Machine.id)
                           .group_by(Machine.account_id)).all())
    last_seen = dict(db.execute(select(LoginSession.account_id, func.max(LoginSession.last_seen))
                                .group_by(LoginSession.account_id)).all())
    last_login = dict(db.execute(select(AuditEntry.account_id, func.max(AuditEntry.time))
                                 .where(AuditEntry.action == "login").group_by(AuditEntry.account_id)).all())
    result = []
    for account in accounts:
        own = machines.get(account.id, [])
        result.append({
            "id": account.id, "company": account.company or account.username, "username": account.username,
            "email": account.email, "created_at": account.created_at, "totp": bool(account.totp_secret),
            "last_login": last_login.get(account.id),
            "last_active": local_from_utc(last_seen.get(account.id)),
            "machines": len(own), "online": sum(1 for m in own if m["online"]), "jobs": jobs.get(account.id, 0),
            "problems": sum(m["problems"] for m in own)})
    return result


def local_from_utc(text_value):
    # Oturum zamanları UTC; panelde yerel saat
    if not text_value:
        return None
    try:
        return datetime.fromisoformat(text_value).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
    except ValueError:
        return None


def db_backup_state():
    # Gece veritabanı yedeği (db-backup.service): en son ne zaman bitti, başarılı mı. systemd okunamazsa None.
    try:
        output = subprocess.run(["systemctl", "show", "db-backup.service", "-p", "ExecMainExitTimestamp",
                                 "-p", "ExecMainStatus"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if not values.get("ExecMainExitTimestamp"):
        return None
    return {"finished": values["ExecMainExitTimestamp"], "ok": values.get("ExecMainStatus") == "0"}


@app.get("/admin/api/overview")
def admin_overview(operator: str = Depends(require_operator)):
    with Session() as db:
        companies = admin_company_rows(db)
        machines = admin_machine_rows(db)
        since = (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")
        runs = db.execute(select(func.count(Run.id), func.sum(case((Run.failed > 0, 1), else_=0)))
                          .where(Run.finished >= since)).one()
        month = datetime.now().replace(day=1).isoformat(timespec="seconds")
    offline_long = [m for m in machines if not m["online"] and not m["shutdown_at"] and m["seen"]
                    and m["seen"] < (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds")]
    failed = [m for m in machines if m["last_failed"]]
    no_totp = [c for c in companies if not c["totp"]]
    manual = [m for m in machines if m["manual"] and m["latest"]]
    try:
        usage = shutil.disk_usage(ROOT_DIR)
        disk = {"used": usage.used, "total": usage.total}
    except OSError:
        disk = None
    db_size = os.path.getsize(DB_PATH) if DATABASE_URL.startswith("sqlite") and os.path.exists(DB_PATH) else None
    return {
        "companies": len(companies), "companies_month": sum(1 for c in companies if (c["created_at"] or "") >= month),
        "machines": len(machines), "online": sum(1 for m in machines if m["online"]),
        "runs_24h": runs[0] or 0, "failed_24h": runs[1] or 0,
        "problems": sum(c["problems"] for c in companies),
        "problem_companies": sum(1 for c in companies if c["problems"]),
        "alerts": {
            "failed": [{"machine": m["name"], "company": m["company"]} for m in failed][:20],
            "offline": [{"machine": m["name"], "company": m["company"], "seen": m["seen"]} for m in offline_long][:20],
            "no_totp": [c["company"] for c in no_totp][:20],
            "manual": [{"machine": m["name"], "company": m["company"], "version": m["version"]} for m in manual][:20]},
        "server": {"uptime": int(time.time() - API_STARTED), "websockets": len(ws_connections),
                   "panels": sum(len(v) for v in panel_listeners.values()), "disk": disk, "db_size": db_size,
                   "db_backup": db_backup_state()}}


@app.get("/admin/api/companies")
def admin_companies(operator: str = Depends(require_operator)):
    with Session() as db:
        return admin_company_rows(db)


@app.get("/admin/api/companies/{account_id}")
def admin_company(account_id: int, operator: str = Depends(require_operator)):
    # Bir şirketin makineleri ve işleri (dosya adları yok: işin kaynağı ve hedef klasörü görünür)
    with Session() as db:
        company = next((c for c in admin_company_rows(db) if c["id"] == account_id), None)
        if company is None:
            raise HTTPException(404, "not_found")
        machines = admin_machine_rows(db, account_id)
        names = {m["id"]: m["name"] for m in machines}
        health = {row.job_id: row for row in db.scalars(select(JobHealth).where(JobHealth.machine_id.in_(names)))}
        jobs = [{"id": job.id, "machine": names.get(job.machine_id), "source": job.source, "target_type": job.target_type,
                 "target": job.target, "mode": job.mode or "copy", "compression": job.compression,
                 "encrypt": bool(job.encrypt), "schedule": job.schedule,
                 "last_success": health[job.id].last_success if job.id in health else None,
                 "last_finished": health[job.id].last_finished if job.id in health else None}
                for job in db.scalars(select(Job).where(Job.machine_id.in_(names)).order_by(Job.id))]
    return {**company, "machine_list": machines, "job_list": jobs}


@app.get("/admin/api/machines")
def admin_machines(operator: str = Depends(require_operator)):
    with Session() as db:
        return admin_machine_rows(db)


@app.get("/admin/api/updates")
def admin_updates(operator: str = Depends(require_operator)):
    # Sunucudaki sürümler (durdurulduysa halted), makinelerin sürüm dağılımı, süren dağıtım
    with Session() as db:
        machines = admin_machine_rows(db)
    result = {}
    for os_name, info in all_releases().items():
        own = [m for m in machines if m["os"] == os_name]
        version = info["version"] if info else None
        rollout = rollouts.get((os_name, version), {})
        result[os_name] = {
            "version": version, "halted": bool(info) and halted(os_name, info),
            "machines": len(own),
            "current": sum(1 for m in own if version and m["version"] == version),
            "updating": sum(1 for m in own if m.get("updating")),
            "manual": sum(1 for m in own if m["manual"] and version and version_older(m["version"], version)),
            "waiting": sum(1 for m in own if not m["manual"] and version and version_older(m["version"], version)
                           and not m.get("updating")),
            "tried": len(rollout.get("tried", ())), "failed": len(rollout.get("failed", {}))}
    versions = {}
    for m in machines:
        if m["version"]:
            row = versions.setdefault((m["os"], m["version"]), {"os": m["os"], "version": m["version"], "count": 0,
                                                              "manual": m["manual"]})
            row["count"] += 1
    return {"releases": result, "slots": UPDATE_SLOTS, "minimum": MIN_SERVICE_VERSION or None,
            "versions": sorted(versions.values(), key=lambda r: (r["os"] or "", version_tuple(r["version"]) or ()),
                               reverse=True)}


AUDIT_GROUPS = {
    "login": ("login", "login_failed", "login_blocked", "logout", "logout_all", "signup", "email_verified",
              "admin_login", "admin_login_failed", "admin_logout"),
    "change": ("job_created", "job_updated", "enroll_code_created", "machine_added", "machine_renamed",
               "channel_added", "channel_deleted", "update_now", "totp_enabled", "recovery_codes_new",
               "restore_requested", "restore_downloaded"),
}


@app.get("/admin/api/audit")
def admin_audit(account_id: Optional[str] = None, kind: Optional[str] = None, days: int = 7,
                before_id: Optional[int] = None, operator: str = Depends(require_operator)):
    # Kayıtlar, yeniden eskiye, 200'er. account_id: şirket ("admin": yönetim paneli), kind: login / change / risky
    since = (datetime.now() - timedelta(days=max(1, min(days, 366)))).isoformat(timespec="seconds")
    query = select(AuditEntry).where(AuditEntry.time >= since)
    if account_id == "admin":
        query = query.where(AuditEntry.operator.is_not(None))
    elif account_id:
        query = query.where(AuditEntry.account_id == int(account_id))
    if kind == "risky":
        query = query.where(AuditEntry.risky == 1)
    elif kind in AUDIT_GROUPS:
        query = query.where(AuditEntry.action.in_(AUDIT_GROUPS[kind]))
    if before_id:
        query = query.where(AuditEntry.id < before_id)
    with Session() as db:
        rows = db.scalars(query.order_by(AuditEntry.id.desc()).limit(200)).all()
        names = dict(db.execute(select(Account.id, func.coalesce(Account.company, Account.username))).all())
    return [{"id": r.id, "time": r.time, "company": names.get(r.account_id) if r.account_id else None,
             "actor": r.actor, "operator": r.operator, "action": r.action, "params": r.params or {},
             "ip": r.ip, "risky": bool(r.risky)} for r in rows]
