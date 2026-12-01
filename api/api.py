import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional

import requests
from fastapi import Body, Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Text, cast, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from starlette.background import BackgroundTask

# Veritabanı bağlantısı ve tablolar models.py'de (SQLAlchemy)
from models import (Account, AuthCode, CloudAccount, EnrollCode, Event, Job, JobChannel, JobHealth, Log, LoginSession, Machine,
                    MachineStatus, Problem, RestoreRequest, Run, Session, TrustedDevice)

LOG_RETENTION_DAYS = 30   # API'de kaç günlük log tutulacak
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")   # panel: index.html, style.css, app.js, fonts/
RESTORE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "restore_tmp")   # servisten gelen dosyalar, indirilene kadar
PASSWORD_ITERATIONS = 600_000   # şifre hash'i kaç tur hesaplanır: tahmin denemelerini yavaşlatır (create_account.py de kullanır)
PASSWORD_MIN_LENGTH = 8         # yeni şifre en az kaç karakter olmalı (create_account.py de kullanır)
LANG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang")
ROOT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LINUX_SERVICE_DIR = os.path.join(ROOT_DIR, "linux-service")   # Linux kurulum betiği (install.sh)
DOWNLOADS_DIR = os.path.join(ROOT_DIR, "downloads")           # derlenmiş kurulum dosyaları (Git'te değil, elle konur)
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
                log.warning("Dil dosyası okunamadı (%s): %s", name, error)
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
    # API başlayınca: ulaşılamayan makineleri dakikada bir kontrol eden arka plan görevi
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
    return response


@app.get("/")
def web():
    # Tarayıcıda API'nin adresi açılınca arayüzü gönder
    return FileResponse(os.path.join(WEB_DIR, "index.html"))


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


@app.get("/downloads/superbackup-linux.tar.gz")
def linux_service_files():
    # Linux servisi (install.sh indirir): derlenmiş program. linux-service\build-linux.bat ile derlenip sunucuda
    # downloads/ klasörüne konur (Windows kurulum dosyası gibi). Kaynak kod makinelere gönderilmez.
    path = os.path.join(DOWNLOADS_DIR, LINUX_PACKAGE)
    if not os.path.exists(path):
        raise HTTPException(404, "setup_not_available")
    return FileResponse(path, filename=LINUX_PACKAGE, media_type="application/gzip")


@app.get("/downloads/" + WINDOWS_SETUP)
def windows_setup():
    # Windows kurulum dosyası: Windows'ta derlenip sunucuda downloads/ klasörüne konur
    path = os.path.join(DOWNLOADS_DIR, WINDOWS_SETUP)
    if not os.path.exists(path):
        raise HTTPException(404, "setup_not_available")
    return FileResponse(path, filename=WINDOWS_SETUP)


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
    db.add(LoginSession(token_hash=token_hash(token), account_id=account_id, created_at=now, last_seen=now))
    response.set_cookie("session", token, **COOKIE)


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
        log.warning("Kod e-postası gönderilemedi: bildirim sistemine ulaşılamadı")
        raise HTTPException(503, "email_unavailable")
    if response.status_code != 202:
        log.warning("Kod e-postası gönderilemedi: %s %s", response.status_code, response.text[:200])
        raise HTTPException(503, "email_unavailable")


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
            raise blocked(LOGIN_BLOCKED[key], now)
        LOGIN_FAILS[key] = fails
        raise wrong("wrong_credentials", LOGIN_MAX_FAILS - len(fails), 401)
    LOGIN_FAILS.pop(key, None)   # doğru şifre: o IP'nin o hesap için yanlış deneme sayacı sıfırlanır
    with Session() as db, db.begin():
        if not account.email_verified_at:
            code = issue_code(db, request, response, "verify", account.id)
            kind, step = "verify", "verify"
        elif trusted_device(db, request.cookies.get("device"), account.id):
            start_session(db, response, account.id)
            return {"next": "done"}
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
            send_auth_email(email, "verify", code, default_language())   # kayıt ekranı varsayılan dilde
    except IntegrityError:
        raise HTTPException(409, "username_taken")
    count()
    return {"next": "verify", "email": email}


@app.post("/auth/verify")
def verify_code(request: Request, response: Response, body: dict = Body(), pending: Optional[str] = Cookie(None)):
    # E-posta kodu: Body {"code"} (+ girişte {"remember": true}). Kayıt doğrulamasında ve yeni tarayıcıdan
    # girişte kullanılır. Doğruysa oturum açılır; girişte istenirse tarayıcı 30 gün hatırlanır.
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
    response.delete_cookie("pending", **COOKIE)
    return {"ok": True, "verified": purpose == "verify"}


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
    response.delete_cookie("pending", **COOKIE)
    return {"changed": True}


@app.post("/logout")
def logout(response: Response, session: Optional[str] = Cookie(None)):
    if session:
        with Session() as db, db.begin():
            db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(session)))
    response.delete_cookie("session", **COOKIE)
    return {"ok": True}


@app.post("/account/logout-all")
def logout_all(response: Response, account_id: int = Depends(require_login)):
    # Hesap: bütün cihazlardan çıkış. Bu tarayıcı dahil bütün oturumlar kapanır, hatırlanan tarayıcılar unutulur.
    with Session() as db, db.begin():
        db.execute(delete(LoginSession).where(LoginSession.account_id == account_id))
        db.execute(delete(TrustedDevice).where(TrustedDevice.account_id == account_id))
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
LIVE_STATES = ("active", "removal_pending")  # makine hâlâ makinede kurulu (kaldırılmadı)


def now_utc():
    return datetime.now(timezone.utc)


def format_code(code):
    # "QH7K29XMB4TP" -> "QH7K-29XM-B4TP"
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def valid_enroll_code(db, request, code):
    # Kurulum kodu geçerliyse kaydını döndürür; değilse 400 (yanlış denemeler IP başına sayılır, çoksa 429).
    # Kaldırma kodu kurulumda geçmez: 400 removal_code (yanlış deneme sayılır).
    ip = request.client.host if request.client else ""
    now = now_utc()
    if ENROLL_BLOCKED.get(ip, now) > now:
        raise blocked(ENROLL_BLOCKED[ip], now)
    enroll = find_code(db, code)
    if enroll is None or enroll.purpose != "setup":
        fails = [t for t in ENROLL_FAILS.get(ip, []) if now - t < ENROLL_FAIL_WINDOW] + [now]
        if len(fails) >= ENROLL_MAX_FAILS:
            ENROLL_BLOCKED[ip] = now + ENROLL_BLOCK
            fails = []
        ENROLL_FAILS[ip] = fails
        raise HTTPException(400, "invalid_code" if enroll is None else "removal_code")
    return enroll


def find_code(db, code):
    # Kodu bul ("QH7K-29XM-B4TP", küçük harf ve boşluklar da olur); yoksa ya da süresi dolduysa None
    code = str(code or "").upper().replace("-", "").replace(" ", "")
    enroll = db.get(EnrollCode, code) if code else None
    if enroll is None or datetime.fromisoformat(enroll.expires_at) <= now_utc():
        return None
    return enroll


def new_code(db):
    # Kullanılmayan rastgele 12 karakterlik kod (süresi dolan kodlar önce silinir)
    db.execute(delete(EnrollCode).where(EnrollCode.expires_at <= now_utc().isoformat(timespec="seconds")))
    while True:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
        if db.get(EnrollCode, code) is None:
            return code


def name_taken(db, account_id, name, except_id=None):
    # Hesapta bu adda çalışan (active / removal_pending) bir makine var mı? Kaldırılmış makinelerin adları serbest.
    query = select(Machine.id).where(Machine.account_id == account_id, Machine.name == name,
                                     Machine.state.in_(LIVE_STATES))
    if except_id:
        query = query.where(Machine.id != except_id)
    return db.scalar(query) is not None


@app.post("/machines/check")
def check_machine(body: dict = Body()):
    # Kurulum (güncelleme): Body {"id", "secret"} (makinedeki machine.json). Bu kimlik sunucuda var mı ve hâlâ
    # hesapta çalışan bir makine mi? Değilse kurulum kod sorar (makine kaldırılmış ya da sunucu sıfırlanmış).
    machine_id, secret = body.get("id"), body.get("secret")
    if not isinstance(machine_id, str) or not isinstance(secret, str):
        return {"known": False, "in_account": False}
    with Session() as db:
        machine = db.get(Machine, machine_id)
    digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    known = machine is not None and hmac.compare_digest(digest, machine.secret_hash)
    return {"known": known,
            "in_account": known and machine.account_id is not None and machine.state in LIVE_STATES}


@app.post("/machines/enroll/check")
def check_enroll_code(request: Request, body: dict = Body()):
    # Kurulum: Body {"code"} -> kod geçerli mi? (kodu harcamaz) Geçerliyse hesabın şirket adı döner
    with Session() as db:
        enroll = valid_enroll_code(db, request, body.get("code"))
        account = db.get(Account, enroll.account_id)
        return {"company": account.company or account.username}


@app.post("/machines/enroll")
def enroll_machine(request: Request, body: dict = Body()):
    # Servis ilk açılışta: Body {"code", "hostname", "system", "version"} -> makine kaydolur ve kodun hesabına eklenir.
    # Gizli anahtar sadece bu cevapta bir kere gönderilir; servis onu machine.json'a yazar.
    # Makinenin adı: kod oluşturulurken yazılan ad, yoksa bilgisayarın adı. Hesapta aynı adda çalışan makine
    # varsa sonuna -2, -3 ... Hesabın e-postasına "kuruldu" bildirimi gider.
    hostname = body.get("hostname")
    if not isinstance(hostname, str) or not hostname.strip():
        raise HTTPException(400, "name_required")
    system = body.get("system") if isinstance(body.get("system"), str) else None
    version = body.get("version") if isinstance(body.get("version"), str) else None
    machine_id = str(uuid.uuid4())
    secret = secrets.token_urlsafe(32)
    with Session() as db, db.begin():
        enroll = valid_enroll_code(db, request, body.get("code"))
        account_id = enroll.account_id
        base = (enroll.name or hostname).strip()
        name, number = base, 2
        while name_taken(db, account_id, name):
            name, number = "%s-%d" % (base, number), number + 1
        db.add(Machine(id=machine_id, secret_hash=hashlib.sha256(secret.encode("utf-8")).hexdigest(), name=name,
                       created_at=datetime.now().isoformat(timespec="seconds"), account_id=account_id,
                       state="active", system=system, version=version))
        db.delete(enroll)
        add_event_log(db, machine_id, account_id, "log.machine_added", {"name": name})
        add_event(db, account_id, machine_id, "machine_added", params={"version": version or ""})
        email_account(db, account_id, machine_id, name, "installed",
                      [("mail.row.system", system, False)] if system else [])
    return {"id": machine_id, "secret": secret, "name": name}


@app.post("/enroll-codes", status_code=201)
def create_enroll_code(body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"name"} (isteğe bağlı) -> yeni kurulum kodu
    name = body.get("name")
    name = name.strip() if isinstance(name, str) and name.strip() else None
    with Session() as db, db.begin():
        if name and name_taken(db, account_id, name):
            raise HTTPException(409, "duplicate_machine_name")
        enroll = EnrollCode(code=new_code(db), account_id=account_id, name=name, purpose="setup",
                            created_at=now_utc().isoformat(timespec="seconds"),
                            expires_at=(now_utc() + ENROLL_LIFETIME).isoformat(timespec="seconds"))
        db.add(enroll)
    return enroll_dict(enroll)


def enroll_dict(enroll):
    return {"code": format_code(enroll.code), "name": enroll.name, "expires_at": enroll.expires_at}


@app.get("/enroll-codes")
def get_enroll_codes(account_id: int = Depends(require_login)):
    # Panel: bu hesabın henüz kullanılmamış, süresi dolmamış kurulum kodları (yeniden eskiye; kaldırma kodları değil)
    with Session() as db:
        codes = db.scalars(select(EnrollCode).where(EnrollCode.account_id == account_id, EnrollCode.purpose == "setup",
                                                    EnrollCode.expires_at > now_utc().isoformat(timespec="seconds"))
                           .order_by(EnrollCode.created_at.desc()))
        return [enroll_dict(enroll) for enroll in codes]


@app.delete("/enroll-codes/{code}")
def cancel_enroll_code(code: str, account_id: int = Depends(require_login)):
    # Panel: kullanılmamış kurulum kodunu iptal et
    with Session() as db, db.begin():
        db.execute(delete(EnrollCode).where(EnrollCode.code == code.upper().replace("-", ""),
                                            EnrollCode.account_id == account_id, EnrollCode.purpose == "setup"))
    return {"cancelled": True}


def require_machine(x_machine_id: Optional[str] = Header(None), x_machine_secret: Optional[str] = Header(None)):
    # Servisin kullandığı adresler: makine id'si ve gizli anahtarı başlıklarda gelir.
    # Gizli anahtarın hash'i DB'dekiyle aynı değilse ya da makine kaldırılmışsa 401. Doğruysa makinenin id'si döner.
    if not x_machine_id or not x_machine_secret:
        raise HTTPException(401, "machine_credentials_required")
    with Session() as db:
        machine = db.get(Machine, x_machine_id)
    digest = hashlib.sha256(x_machine_secret.encode("utf-8")).hexdigest()
    if machine is None or not hmac.compare_digest(digest, machine.secret_hash) or not still_installed(machine):
        raise HTTPException(401, "wrong_machine_credentials")
    return x_machine_id


def still_installed(machine):
    # Servis makinede hâlâ kurulu mu: çalışan makine ya da kaldırılması beklenirken panelden silinmiş makine
    # (o da bağlanınca kendini kaldırır)
    return machine.state in LIVE_STATES or (machine.state == "deleted" and machine.removed_at is None)


def must_remove(machine):
    # Servis kendini kaldırmalı mı? (panelden kaldır dendi ya da kaldırma beklenirken panelden silindi)
    return machine.state == "removal_pending" or (machine.state == "deleted" and machine.removed_at is None)


def add_event_log(db, machine_id, account_id, code, params):
    # Makinenin kurulması / kaldırılması o makinenin loglarına da yazılır (kod + değerler)
    db.add(Log(machine_id=machine_id, account_id=account_id, time=datetime.now().isoformat(timespec="milliseconds"),
               level="INFO", code=code, params=params))


def machine_dict(m):
    # state: active / removal_pending / removed
    # removed_via + removed_by: nereden kaldırıldı ("panel" ise kaldıran kullanıcının adı da)
    # removal_warned_at: kaldırma 24 saattir bekliyor (panelde kırmızı çerçeve)
    return {"id": m.id, "name": m.name, "created_at": m.created_at, "state": m.state,
            "removal_requested_at": m.removal_requested_at, "removal_warned_at": m.removal_warned_at,
            "removed_at": m.removed_at,
            "removed_via": m.removed_via, "removed_by": m.removed_by, "system": m.system, "version": m.version,
            "service_state": m.service_state, "service_state_at": m.service_state_at}


@app.get("/machines")
def get_machines(account_id: int = Depends(require_login)):
    # Panel: bu hesabın makineleri (panelden silinmiş olanlar hariç)
    with Session() as db:
        machines = db.scalars(select(Machine).where(Machine.account_id == account_id, Machine.state != "deleted")
                              .order_by(Machine.name, Machine.id))
        return [machine_dict(m) for m in machines]


def machine_name_or_400(body):
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(400, "name_required")
    return name.strip()


def own_machine(db, machine_id, account_id, states=LIVE_STATES):
    # Makine bu hesabın değilse ya da durumu states içinde değilse 404; makineyi döndürür
    machine = db.scalar(select(Machine).where(Machine.id == machine_id, Machine.account_id == account_id,
                                              Machine.state.in_(states)))
    if machine is None:
        raise HTTPException(404, "machine_not_found")
    return machine


def username_of(db, account_id):
    return db.scalar(select(Account.username).where(Account.id == account_id))


@app.put("/machines/{machine_id}/name")
def rename_machine(machine_id: str, body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: makinenin adını değiştir (aynı hesapta aynı adda çalışan iki makine olamaz)
    name = machine_name_or_400(body)
    with Session() as db, db.begin():
        own_machine(db, machine_id, account_id)
        if name_taken(db, account_id, name, except_id=machine_id):
            raise HTTPException(409, "duplicate_machine_name")
        db.execute(update(Machine).where(Machine.id == machine_id).values(name=name))
    return {"id": machine_id, "name": name}


# ---------------- Servisin durumu (İş 2) ----------------
# Servis haber vererek durur ya da başlar; panel makinenin durumunu buradan bilir:
# - Running: servis çalışıyor (5 saniyede bir durum gönderiyor)
# - Stopped: biri servisi durdurdu (Hizmetler, systemctl stop ...). 2 dakika içinde tekrar başlamazsa sorun açılır
#   ve bildirim gider (güncellemede servis birkaç saniye durur: o yüzden 2 dakika beklenir); başlayınca kapanır.
# - Shutdown: bilgisayar kapandı (normal; sorun açılmaz)
# - Unreachable: servis haber vermeden 15 dakikadır susuyor (elektrik kesildi, internet gitti, makine çöktü...)
# Ayrıca servis şunları bildirir: beklenmedik şekilde sonlandırıldı (öldürüldü / çöktü), dosyaları silindi ya da
# değiştirildi, zorla kaldırıldı (kaldırma kodu olmadan Windows'tan / systemd'den silindi).
# Makinenin işlerinde kanal varsa bildirim kanallara, yoksa hesabın e-postasına gider.
MACHINE_PROBLEMS = ("offline", "stopped", "files_changed")   # makinenin kendisiyle ilgili sorunlar
STOPPED_NOTIFY_AFTER = timedelta(minutes=2)   # durdurulan servis bu kadar sürede başlamazsa bildirim
SILENT_AFTER = timedelta(minutes=15)          # haber vermeden bu kadar susan makine "ulaşılamıyor"


@app.post("/machine/stopping")
def service_stopping(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis durmadan hemen önce: Body {"reason": "stop" | "shutdown"}
    reason = body.get("reason")
    if reason not in ("stop", "shutdown"):
        raise HTTPException(400, "invalid_reason")
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        machine.service_state = "stopped" if reason == "stop" else "shutdown"
        machine.service_state_at = datetime.now().isoformat(timespec="seconds")
        add_event_log(db, machine_id, machine.account_id, "log.service_stopped_" + reason, {"name": machine.name})
        if reason == "stop":
            add_event(db, machine.account_id, machine_id, "service_stopped")
    return {"saved": True}


@app.post("/machine/started")
def service_started(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis başlarken: Body {"unexpected": true/false, "files_ok": true/false}
    # unexpected: önceki çalışma düzgün kapanmadan bitti (öldürüldü, çöktü ya da elektrik kesildi)
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        mark_running(db, machine)
        # Dosyalarla ilgili sorun servis yeniden başlayınca kapanır (yeniden kurulmuş / onarılmış olabilir)
        close_problem(db, machine.account_id, machine_id, machine.name, "files_changed", 0, "", [])
        if body.get("unexpected"):
            add_event_log(db, machine_id, machine.account_id, "log.service_killed", {"name": machine.name})
            add_event(db, machine.account_id, machine_id, "service_killed")
            notify(db, machine.account_id, machine_id, machine.name, "killed", [], to_account=True)
    return {"saved": True}


def mark_running(db, machine):
    # Servis tekrar haber verdi: durdurulmuşsa "başladı" (sorun açıldıysa kapanır, "düzeldi" bildirimi gider)
    if machine.service_state == "running":
        return
    was_stopped = machine.service_state == "stopped"
    machine.service_state = "running"
    machine.service_state_at = datetime.now().isoformat(timespec="seconds")
    if was_stopped:
        add_event_log(db, machine.id, machine.account_id, "log.service_started_again", {"name": machine.name})
        add_event(db, machine.account_id, machine.id, "service_started")
        close_problem(db, machine.account_id, machine.id, machine.name, "stopped", 0, "", [])


@app.post("/machine/files-changed")
def files_changed(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis kendi klasöründe silinen ya da değiştirilen dosya gördü: Body {"deleted": [...], "changed": [...]}
    deleted = [str(p) for p in body.get("deleted") or []][:50]
    changed = [str(p) for p in body.get("changed") or []][:50]
    if not deleted and not changed:
        return {"saved": False}
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        params = {"deleted": len(deleted), "changed": len(changed)}
        add_event_log(db, machine_id, machine.account_id, "log.files_changed",
                      {"name": machine.name, "files": ", ".join(deleted + changed)})
        rows = [("mail.row.deleted_files", "\n".join(deleted), True)] if deleted else []
        rows += [("mail.row.changed_files", "\n".join(changed), True)] if changed else []
        open_problem(db, machine.account_id, machine_id, machine.name, "files_changed", 0, "", rows, params,
                     to_account=True)
    return {"saved": True}


@app.post("/machine/force-removed")
def force_removed(machine_id: str = Depends(require_machine)):
    # Servis Windows'tan / systemd'den kaldırma kodu olmadan silindi (sc delete, servis dosyasını silmek...).
    # Servis bunu fark edince haber verir ve kendi dosyalarını siler. Sunucuda makine "removed" olur
    # (nasıl: zorla), kimliği artık kabul edilmez.
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        finish_removal(db, machine, "forced", None)
    return {"removed": True}


def check_service_states():
    # Durdurulmuş ve 2 dakikadır başlamamış servis: sorun açılır, bildirim gider.
    # Haber vermeden 15 dakikadır susan makine: "ulaşılamıyor" sorunu açılır, bildirim gider.
    # (Durdurulan ya da kapanan makine haber verdiği için ulaşılamıyor sayılmaz.)
    now = datetime.now()
    with Session() as db, db.begin():
        rows = db.execute(select(Machine, MachineStatus).join(MachineStatus, MachineStatus.machine_id == Machine.id)
                          .where(Machine.account_id.is_not(None), Machine.state.in_(LIVE_STATES))).all()
        for machine, status in rows:
            last_seen = datetime.fromisoformat(status.updated_at)
            if machine.service_state == "stopped":
                since = datetime.fromisoformat(machine.service_state_at or status.updated_at)
                if now - since >= STOPPED_NOTIFY_AFTER:
                    open_problem(db, machine.account_id, machine.id, machine.name, "stopped", 0, "",
                                 [("mail.row.stopped_at", {"date": since}, False)],
                                 {"since": since.isoformat(timespec="minutes")}, to_account=True)
            elif machine.service_state == "running" and now - last_seen >= SILENT_AFTER:
                open_problem(db, machine.account_id, machine.id, machine.name, "offline", 0, "",
                             [("mail.row.last_seen", {"date": last_seen}, False)],
                             {"last_seen": last_seen.isoformat(timespec="minutes")}, to_account=True)


# ---------------- Makineyi kaldırmak ----------------
# Üç yol, sonuç aynı (servis ve bütün dosyaları makineden silinir, makine "removed" olur):
# - Panelde çöp kutusu: makine "removal_pending" olur. Servis 5 saniyede bir durum gönderirken cevapta
#   "remove": true görür, sunucuya haber verir (/machine/remove, via "panel") ve kendini kaldırır.
#   Makine kapalıysa açılınca kaldırılır; o zamana kadar panelden vazgeçilebilir.
# - Makinede (tepsi ikonu › Remove, Windows'un Uygulamalar listesi, Linux'ta komut): panelden alınan kaldırma
#   koduyla. Kod sadece kendi makinesini kaldırır.
# Kaldırılınca: makinenin işleri silinir, loga ve olaylara satır düşer, işlerin kanallarına ve hesabın
# e-postasına bildirim gider. Buluttaki yedeklere dokunulmaz. Makine panelde "Removed machines" altında kalır;
# oradan silinince (deleted) görünmez olur ama logları ve olayları adıyla kalır.
REMOVE_MAX_FAILS = 5                       # aynı makinede 10 dakikada 5 yanlış kaldırma kodu
REMOVE_FAIL_WINDOW = timedelta(minutes=10)
REMOVE_BLOCK = timedelta(minutes=10)       # -> 10 dakika kod denenemez
REMOVE_FAILS = {}                          # makine id'si -> yanlış denemelerin zamanları (hafızada)
REMOVE_BLOCKED = {}                        # makine id'si -> engelin biteceği zaman (hafızada)
REMOVED_VIA = ("panel", "tray", "apps", "command")   # "forced": servis kodsuz silindi (/machine/force-removed)


def via_value(via, by=None):
    # Loglarda ve olaylarda "nereden kaldırıldı": kod + değerler (panel dil dosyasından yazar)
    return {"code": "removed_via." + via, "params": {"user": by or ""}}


@app.post("/machines/{machine_id}/removal-code", status_code=201)
def create_removal_code(machine_id: str, account_id: int = Depends(require_login)):
    # Panel: bu makineyi kaldırmak için kod (24 saat, tek kullanımlık). Makinenin önceki kaldırma kodu iptal olur.
    with Session() as db, db.begin():
        own_machine(db, machine_id, account_id, ("active",))
        db.execute(delete(EnrollCode).where(EnrollCode.purpose == "remove", EnrollCode.machine_id == machine_id))
        enroll = EnrollCode(code=new_code(db), account_id=account_id, purpose="remove", machine_id=machine_id,
                            created_at=now_utc().isoformat(timespec="seconds"),
                            expires_at=(now_utc() + ENROLL_LIFETIME).isoformat(timespec="seconds"))
        db.add(enroll)
    return {"code": format_code(enroll.code), "expires_at": enroll.expires_at}


@app.delete("/machines/{machine_id}")
def request_removal(machine_id: str, account_id: int = Depends(require_login)):
    # Panel (çalışan makinede çöp kutusu): makine "removal_pending" olur; servis kendini kaldırınca "removed"
    with Session() as db, db.begin():
        machine = own_machine(db, machine_id, account_id)
        if machine.state == "removal_pending":
            return machine_dict(machine)
        by = username_of(db, account_id)
        machine.state = "removal_pending"
        machine.removal_requested_at = datetime.now().isoformat(timespec="seconds")
        machine.removed_by = by
        add_event_log(db, machine_id, account_id, "log.removal_requested", {"name": machine.name, "user": by})
        add_event(db, account_id, machine_id, "removal_requested", params={"user": by})
    return machine_dict(machine)


@app.post("/machines/{machine_id}/cancel-removal")
def cancel_removal(machine_id: str, account_id: int = Depends(require_login)):
    # Panel: makine henüz kaldırılmadıysa vazgeç (tekrar "active")
    with Session() as db, db.begin():
        machine = own_machine(db, machine_id, account_id, ("removal_pending",))
        by = username_of(db, account_id)
        machine.state = "active"
        machine.removal_requested_at = None
        machine.removal_warned_at = None
        machine.removed_by = None
        add_event_log(db, machine_id, account_id, "log.removal_cancelled", {"name": machine.name, "user": by})
        add_event(db, account_id, machine_id, "removal_cancelled", params={"user": by})
    return machine_dict(machine)


def valid_removal_code(db, machine, code):
    # Kaldırma kodu bu makinenin mi? Değilse 400: invalid_code (yok / süresi dolmuş), setup_code (kurulum kodu),
    # other_machine_code (başka makinenin kodu); kalan deneme X-Attempts-Left'te. 5. yanlışta 10 dakika 429.
    now = now_utc()
    if REMOVE_BLOCKED.get(machine.id, now) > now:
        raise blocked(REMOVE_BLOCKED[machine.id], now)
    enroll = find_code(db, code)
    if enroll is not None and enroll.purpose == "remove" and enroll.machine_id == machine.id:
        REMOVE_FAILS.pop(machine.id, None)
        return enroll
    fails = [t for t in REMOVE_FAILS.get(machine.id, []) if now - t < REMOVE_FAIL_WINDOW] + [now]
    if len(fails) >= REMOVE_MAX_FAILS:
        REMOVE_BLOCKED[machine.id] = now + REMOVE_BLOCK
        REMOVE_FAILS[machine.id] = []
        raise blocked(REMOVE_BLOCKED[machine.id], now)
    REMOVE_FAILS[machine.id] = fails
    reason = "invalid_code" if enroll is None else "setup_code" if enroll.purpose == "setup" else "other_machine_code"
    raise wrong(reason, REMOVE_MAX_FAILS - len(fails))


@app.get("/machine/info")
def machine_info(machine_id: str = Depends(require_machine)):
    # Makinede tepsi ikonunun About penceresi için: makinenin adı, bağlı olduğu hesap (şirket adı) ve kurulma zamanı
    with Session() as db:
        machine = db.get(Machine, machine_id)
        account = db.get(Account, machine.account_id) if machine.account_id else None
        return {"name": machine.name, "created_at": machine.created_at,
                "account": (account.company or account.username) if account else None}


@app.post("/machine/remove/check")
def check_removal(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Makinede (tepsi / Uygulamalar listesi / komut): Body {"code"} -> kod bu makinenin kaldırma kodu mu?
    # Kodu harcamaz. Panelden kaldır dendiyse (removal_pending) kod gerekmez.
    with Session() as db:
        machine = db.get(Machine, machine_id)
        if not must_remove(machine):
            valid_removal_code(db, machine, body.get("code"))
    return {"ok": True, "name": machine.name}


@app.post("/machine/remove")
def confirm_removal(body: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis kendini kaldırmadan hemen önce: Body {"via", "code"}.
    # via "panel": panelden kaldır denmiş olmalı (kod gerekmez). Diğerleri (tray / apps / command): kaldırma kodu.
    # Sunucuda kaldırma burada tamamlanır; bu cevaptan sonra makinenin kimliği artık kabul edilmez.
    via = body.get("via")
    if via not in REMOVED_VIA:
        raise HTTPException(400, "invalid_via")
    with Session() as db, db.begin():
        machine = db.get(Machine, machine_id)
        if via == "panel":
            if not must_remove(machine):
                raise HTTPException(409, "removal_not_requested")
        else:
            db.delete(valid_removal_code(db, machine, body.get("code")))
        finish_removal(db, machine, via, machine.removed_by if via == "panel" else None)
    return {"removed": True}


def finish_removal(db, machine, via, by):
    # Makine kaldırıldı: işleri, sorunları ve kodları silinir; log, olay ve bildirimler
    # Kaldırılması beklenirken panelden silinmiş makine: sadece kaldırıldığı not edilir, satırı görünmez kalır
    account_id, name = machine.account_id, machine.name
    if machine.state == "deleted":
        machine.removed_at = datetime.now().isoformat(timespec="seconds")
        machine.removed_via = via
        add_event_log(db, machine.id, account_id, "log.machine_removed", {"name": name, "via": via_value(via, machine.removed_by)})
        return
    # İşlerin kanallarına bildirim: işler silinmeden önce (hangi kanallara gideceği işlerden bulunuyor)
    rows = [("mail.row.removed_via", {"text": "removed_via." + via, "params": {"user": by or ""}}, False)]
    kind = "force_removed" if via == "forced" else "removed"   # zorla: "kod olmadan silindi" uyarısı
    notify(db, account_id, machine.id, name, kind, rows)
    email_account(db, account_id, machine.id, name, kind, rows)
    db.execute(delete(Job).where(Job.machine_id == machine.id))
    db.execute(delete(Problem).where(Problem.machine_id == machine.id))
    db.execute(delete(JobHealth).where(JobHealth.machine_id == machine.id))
    db.execute(delete(EnrollCode).where(EnrollCode.machine_id == machine.id))
    db.execute(delete(MachineStatus).where(MachineStatus.machine_id == machine.id))
    machine.state = "removed"
    machine.removed_at = datetime.now().isoformat(timespec="seconds")
    machine.removed_via = via
    machine.removed_by = by
    add_event_log(db, machine.id, account_id, "log.machine_removed", {"name": name, "via": via_value(via, by)})
    add_event(db, account_id, machine.id, "machine_removed", params={"via": via_value(via, by)})


@app.delete("/machines/{machine_id}/record")
def delete_machine_record(machine_id: str, account_id: int = Depends(require_login)):
    # Panel: makineyi panelden sil. Logları ve olayları kalır.
    # - Kaldırılmış makine ("Removed machines" altında çöp kutusu)
    # - Kaldırılması bekleyen makine (makine bozulup hiç gelmeyebilir): işleri de silinir; makine bir gün
    #   bağlanırsa yine kendini kaldırır
    with Session() as db, db.begin():
        machine = own_machine(db, machine_id, account_id, ("removed", "removal_pending"))
        if machine.state == "removal_pending":
            for table in (Job, Problem, JobHealth, MachineStatus):
                db.execute(delete(table).where(table.machine_id == machine_id))
            db.execute(delete(EnrollCode).where(EnrollCode.machine_id == machine_id))
            by = username_of(db, account_id)
            add_event_log(db, machine_id, account_id, "log.machine_deleted_pending", {"name": machine.name, "user": by})
            add_event(db, account_id, machine_id, "machine_deleted_pending", params={"user": by})
        machine.state = "deleted"
    return {"deleted": True}


@app.delete("/machines")
def delete_removed_machines(account_id: int = Depends(require_login)):
    # Panel ("Delete all"): bütün kaldırılmış makineleri panelden sil
    with Session() as db, db.begin():
        count = db.execute(update(Machine).where(Machine.account_id == account_id, Machine.state == "removed")
                           .values(state="deleted")).rowcount
    return {"deleted": count}


def email_account(db, account_id, machine_id, machine_name, kind, details, params=None):
    # Hesabın e-postasına bildirim (kanal olmadan, doğrudan adrese): makine kuruldu / kaldırıldı.
    # Arka planda gönderilir; gönderilemezse makinenin loglarına yazılır.
    account = db.get(Account, account_id)
    settings = notification_settings()
    if account is None or not account.email:
        return
    if settings is None:
        notification_failed_log(machine_id, account_id, kind, "not_configured", db)
        return
    title, plain, body = build_mail(kind, machine_name, list(details), settings.get("panel_url"), params,
                                    account_language(db, account_id))
    message = {"owner": "backup-system", "to": {"type": "email", "address": account.email}, "title": title,
               "text": plain, "html": body}

    def worker():
        try:
            response = notification_request(settings, "POST", "/messages", json=message)
        except requests.RequestException:
            notification_failed_log(machine_id, account_id, kind, "unreachable")
            return
        if response.status_code != 202:
            notification_failed_log(machine_id, account_id, kind, "rejected")

    threading.Thread(target=worker, daemon=True).start()


# ---------------- Bulut hesapları (İş 3) ----------------
# pCloud ve Google Drive hesapları panelden bir kere bağlanır (Ayarlar › Cloud accounts); işler listeden seçer.
# Token'lar makinelere hiç gitmez, sunucuda şifreli durur. Servis yedek alacağı zaman token'ı sunucudan ister
# (/machine/cloud-token/<id>) ve sadece hafızada tutar. Drive'da servise 1 saatlik geçici anahtar verilir.
# - pCloud: "Connect pCloud" -> pCloud'un giriş sayfası -> izin -> pCloud panele geri döner (/oauth/pcloud/callback)
# - Drive: "Connect Google Drive" -> panel bir kod gösterir -> kullanıcı google.com/device'ta kodu girer ->
#   sunucu birkaç saniyede bir Google'a "izin verildi mi?" diye sorar (domain gerekmez)
# Uygulama bilgileri (client id / secret) api/cloud.json'da, Git'e girmez:
#   {"pcloud": {"client_id": "...", "client_secret": "..."}, "gdrive": {"client_id": "...", "client_secret": "..."}}
# Token'ları şifreleyen anahtar api/cloud.key: ilk kullanımda oluşur, Git'e girmez. Silinirse bulut hesapları
# yeniden bağlanmalı.
CLOUD_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cloud.json")
CLOUD_KEY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cloud.key")
CLOUD_TIMEOUT = 15
CLOUD_CONNECT_LIFETIME = timedelta(minutes=10)   # bağlama işlemi bu sürede bitmeli
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"   # Drive: sadece bu uygulamanın oluşturduğu dosyalar
PCLOUD_CONNECTS = {}   # state -> (hesap id, son geçerlilik): pCloud'a gidip dönen kullanıcı kim (hafızada)
DRIVE_CONNECTS = {}    # bağlama id -> {...}: Google'ın verdiği kod ve durum (hafızada)
DRIVE_ACCESS = {}      # bulut hesabı id -> (1 saatlik anahtar, son geçerlilik): her istekte Google'a gitmesin
CLOUD_TYPES = [name for name, info in TARGET_TYPES.items() if info.get("cloud")]   # targets.json: "cloud": true


def cloud_config():
    try:
        with open(CLOUD_CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def cloud_cipher():
    # Token'ları şifreleyen anahtar (Fernet: AES + bütünlük kontrolü). Yoksa oluşturulur, sadece sahibi okuyabilir.
    from cryptography.fernet import Fernet
    if not os.path.exists(CLOUD_KEY_PATH):
        descriptor = os.open(CLOUD_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as f:
            f.write(Fernet.generate_key())
    with open(CLOUD_KEY_PATH, "rb") as f:
        return Fernet(f.read().strip())


def seal(data):
    return cloud_cipher().encrypt(json.dumps(data).encode("utf-8")).decode("ascii")


def unseal(text):
    return json.loads(cloud_cipher().decrypt(text.encode("ascii")).decode("utf-8"))


def save_cloud_account(account_id, kind, name, secret):
    with Session() as db, db.begin():
        db.add(CloudAccount(account_id=account_id, kind=kind, name=name, secret=seal(secret),
                            created_at=datetime.now().isoformat(timespec="seconds")))


def panel_base(request):
    # Panelin adresi (pCloud'un dönüş adresi bununla kurulur): cloud.json'da "panel_url" varsa o
    return (cloud_config().get("panel_url") or str(request.base_url)).rstrip("/")


@app.get("/cloud-accounts")
def get_cloud_accounts(account_id: int = Depends(require_login)):
    # Panel: bu hesabın bulut hesapları (token'lar değil) ve hangi türlerin bağlanabildiği (cloud.json'da var mı)
    config = cloud_config()
    with Session() as db:
        rows = db.scalars(select(CloudAccount).where(CloudAccount.account_id == account_id)
                          .order_by(CloudAccount.kind, CloudAccount.name)).all()
        used = dict(db.execute(select(Job.cloud_account_id, func.count()).where(
            Job.cloud_account_id.in_([r.id for r in rows])).group_by(Job.cloud_account_id)).all())
        return {"accounts": [{"id": r.id, "kind": r.kind, "name": r.name, "created_at": r.created_at,
                              "jobs": used.get(r.id, 0)} for r in rows],
                "available": {kind: bool(config.get(kind, {}).get("client_id")) for kind in CLOUD_TYPES}}


@app.delete("/cloud-accounts/{cloud_id}")
def delete_cloud_account(cloud_id: int, account_id: int = Depends(require_login)):
    # Panel: bulut hesabını kaldır (bir iş kullanıyorsa 409: önce işin hedefi değişmeli)
    with Session() as db, db.begin():
        row = db.scalar(select(CloudAccount).where(CloudAccount.id == cloud_id, CloudAccount.account_id == account_id))
        if row is None:
            raise HTTPException(404, "cloud_account_not_found")
        if db.scalar(select(Job.id).where(Job.cloud_account_id == cloud_id)) is not None:
            raise HTTPException(409, "cloud_account_in_use")
        db.delete(row)
    DRIVE_ACCESS.pop(cloud_id, None)
    return {"deleted": True}


# ----- pCloud -----
@app.post("/cloud-accounts/pcloud/connect")
def pcloud_connect(request: Request, account_id: int = Depends(require_login)):
    # Panel: pCloud'un giriş sayfasının adresi (panel kullanıcıyı oraya gönderir)
    app_info = cloud_config().get("pcloud") or {}
    if not app_info.get("client_id"):
        raise HTTPException(409, "cloud_not_configured")
    state = secrets.token_urlsafe(24)
    now = now_utc()
    for key in [k for k, (_, until) in PCLOUD_CONNECTS.items() if until < now]:
        del PCLOUD_CONNECTS[key]
    PCLOUD_CONNECTS[state] = (account_id, now + CLOUD_CONNECT_LIFETIME)
    query = urllib.parse.urlencode({"client_id": app_info["client_id"], "response_type": "code", "state": state,
                                    "redirect_uri": panel_base(request) + "/oauth/pcloud/callback"})
    return {"url": "https://my.pcloud.com/oauth2/authorize?" + query}


@app.get("/oauth/pcloud/callback")
def pcloud_callback(request: Request, code: str = "", state: str = "", hostname: str = "api.pcloud.com"):
    # pCloud izin verildikten sonra kullanıcıyı buraya gönderir (code ile). Token alınır, şifreli saklanır,
    # kullanıcı panele döner (Ayarlar › Cloud accounts).
    back = panel_base(request) + "/?cloud="
    entry = PCLOUD_CONNECTS.pop(state, None)
    if entry is None or entry[1] < now_utc() or not code:
        return RedirectResponse(back + "failed")
    if hostname not in ("api.pcloud.com", "eapi.pcloud.com"):   # pCloud'un ABD ve Avrupa sunucuları
        return RedirectResponse(back + "failed")
    app_info = cloud_config().get("pcloud") or {}
    api_base = "https://" + hostname
    try:
        answer = requests.get(api_base + "/oauth2_token", timeout=CLOUD_TIMEOUT, params={
            "client_id": app_info.get("client_id"), "client_secret": app_info.get("client_secret"), "code": code}).json()
        if answer.get("result") != 0:
            return RedirectResponse(back + "failed")
        token = answer["access_token"]
        info = requests.get(api_base + "/userinfo", timeout=CLOUD_TIMEOUT,
                            headers={"Authorization": "Bearer " + token}).json()
    except (requests.RequestException, ValueError, KeyError):
        return RedirectResponse(back + "failed")
    save_cloud_account(entry[0], "pcloud", info.get("email") or "pCloud", {"api": api_base, "access_token": token})
    return RedirectResponse(back + "connected")


# ----- Google Drive (cihaz kodu: domain gerekmez) -----
@app.post("/cloud-accounts/gdrive/connect")
def drive_connect(account_id: int = Depends(require_login)):
    # Panel: Google'dan bir kod al. Kullanıcı google.com/device'ta bu kodu girip izin verir.
    app_info = cloud_config().get("gdrive") or {}
    if not app_info.get("client_id"):
        raise HTTPException(409, "cloud_not_configured")
    try:
        answer = requests.post("https://oauth2.googleapis.com/device/code", timeout=CLOUD_TIMEOUT,
                               data={"client_id": app_info["client_id"], "scope": DRIVE_SCOPE}).json()
        device_code = answer["device_code"]
    except (requests.RequestException, ValueError, KeyError):
        raise HTTPException(502, "cloud_unreachable")
    connect_id = secrets.token_urlsafe(16)
    now = now_utc()
    for key in [k for k, c in DRIVE_CONNECTS.items() if c["until"] < now]:
        del DRIVE_CONNECTS[key]
    DRIVE_CONNECTS[connect_id] = {"account_id": account_id, "device_code": device_code,
                                  "interval": int(answer.get("interval", 5)), "next": now,
                                  "until": now + timedelta(seconds=int(answer.get("expires_in", 600)))}
    return {"id": connect_id, "user_code": answer["user_code"],
            "url": answer.get("verification_url") or answer.get("verification_uri") or "https://www.google.com/device",
            "expires_in": int(answer.get("expires_in", 600))}


@app.get("/cloud-accounts/gdrive/connect/{connect_id}")
def drive_connect_status(connect_id: str, account_id: int = Depends(require_login)):
    # Panel birkaç saniyede bir sorar: kullanıcı Google'da izin verdi mi?
    # Cevap: {"state": "waiting" | "connected" | "denied" | "expired"}
    entry = DRIVE_CONNECTS.get(connect_id)
    if entry is None or entry["account_id"] != account_id:
        return {"state": "expired"}
    now = now_utc()
    if entry["until"] < now:
        DRIVE_CONNECTS.pop(connect_id, None)
        return {"state": "expired"}
    if now < entry["next"]:
        return {"state": "waiting"}   # Google'a çok sık sorulmasın
    entry["next"] = now + timedelta(seconds=entry["interval"])
    app_info = cloud_config().get("gdrive") or {}
    try:
        answer = requests.post("https://oauth2.googleapis.com/token", timeout=CLOUD_TIMEOUT, data={
            "client_id": app_info.get("client_id"), "client_secret": app_info.get("client_secret"),
            "device_code": entry["device_code"], "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}).json()
    except (requests.RequestException, ValueError):
        return {"state": "waiting"}
    error = answer.get("error")
    if error in ("authorization_pending", "slow_down"):
        if error == "slow_down":
            entry["interval"] += 5
        return {"state": "waiting"}
    DRIVE_CONNECTS.pop(connect_id, None)
    if error or not answer.get("refresh_token"):
        return {"state": "denied" if error == "access_denied" else "expired"}
    name = "Google Drive"
    try:
        about = requests.get("https://www.googleapis.com/drive/v3/about", timeout=CLOUD_TIMEOUT,
                             params={"fields": "user(emailAddress)"},
                             headers={"Authorization": "Bearer " + answer["access_token"]}).json()
        name = about.get("user", {}).get("emailAddress") or name
    except (requests.RequestException, ValueError):
        pass
    save_cloud_account(account_id, "gdrive", name, {"refresh_token": answer["refresh_token"]})
    return {"state": "connected"}


# ----- Servise token -----
@app.get("/machine/cloud-token/{cloud_id}")
def machine_cloud_token(cloud_id: int, machine_id: str = Depends(require_machine)):
    # Servis yedek alırken: bu bulut hesabının anahtarı. Sadece bu makinenin bir işi o hesabı kullanıyorsa verilir.
    # pCloud: {"kind", "api", "access_token"}; Drive: {"kind", "access_token", "expires_in"} (1 saatlik).
    # Servis bunu diske yazmaz, hafızada tutar.
    with Session() as db:
        if db.scalar(select(Job.id).where(Job.machine_id == machine_id, Job.cloud_account_id == cloud_id)) is None:
            raise HTTPException(404, "cloud_account_not_found")
        row = db.get(CloudAccount, cloud_id)
        if row is None:
            raise HTTPException(404, "cloud_account_not_found")
        kind, secret = row.kind, unseal(row.secret)
    if kind == "pcloud":
        return {"kind": "pcloud", "api": secret["api"], "access_token": secret["access_token"]}
    cached = DRIVE_ACCESS.get(cloud_id)
    if cached and cached[1] > now_utc() + timedelta(minutes=5):
        return {"kind": "gdrive", "access_token": cached[0],
                "expires_in": int((cached[1] - now_utc()).total_seconds())}
    app_info = cloud_config().get("gdrive") or {}
    try:
        answer = requests.post("https://oauth2.googleapis.com/token", timeout=CLOUD_TIMEOUT, data={
            "client_id": app_info.get("client_id"), "client_secret": app_info.get("client_secret"),
            "refresh_token": secret["refresh_token"], "grant_type": "refresh_token"}).json()
    except (requests.RequestException, ValueError):
        raise HTTPException(502, "cloud_unreachable")
    if "access_token" not in answer:
        raise HTTPException(409, "cloud_token_invalid")   # izin geri alınmış: hesap panelden yeniden bağlanmalı
    expires = now_utc() + timedelta(seconds=int(answer.get("expires_in", 3600)))
    DRIVE_ACCESS[cloud_id] = (answer["access_token"], expires)
    return {"kind": "gdrive", "access_token": answer["access_token"], "expires_in": int(answer.get("expires_in", 3600))}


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
    with Session() as db:
        if machine_id is not None:
            jobs = db.scalars(select(Job).where(Job.machine_id == machine_id).order_by(Job.id)).all()
            return [job_dict(job) for job in jobs]
        jobs = db.scalars(select(Job).where(Job.machine_id.in_(own_machines(account_id))).order_by(Job.id)).all()
        # Panel: her işin bildirim kanalları da gider (servislere gitmez, onlar bildirimle ilgilenmez)
        channels = {}
        for link in db.scalars(select(JobChannel).where(JobChannel.job_id.in_([job.id for job in jobs]))):
            channels.setdefault(link.job_id, []).append(link.channel_id)
    return [dict(job_dict(job), channel_ids=channels.get(job.id, [])) for job in jobs]


def own_machines(account_id):
    # Bu hesabın kurulu (kaldırılmamış) makinelerinin id'leri (sorgu içinde: "makinesi bu hesabın olan ...")
    return select(Machine.id).where(Machine.account_id == account_id, Machine.state.in_(LIVE_STATES))


def job_dict(job):
    # İş -> panele ve servise giden biçim
    # cloud_account_id: hedef bulutsa hangi bulut hesabına (servis token'ı bununla ister)
    return {"id": job.id, "machine_id": job.machine_id, "source": job.source, "target_type": job.target_type,
            "target": job.target, "schedule": job.schedule, "mode": job.mode, "compression": job.compression,
            "backup_type": job.backup_type, "cloud_account_id": job.cloud_account_id}


def check_job_body(db, job, account_id):
    # Panelden gelen iş: makinesi bu hesabın çalışan (kaldırılması istenmemiş) bir makinesi olmalı, hedef türü yazılmış olmalı
    if db.scalar(select(Machine.id).where(Machine.id == job.get("machine_id"), Machine.account_id == account_id,
                                          Machine.state == "active")) is None:
        raise HTTPException(400, "job_machine_not_in_account")
    if not job.get("target_type"):
        raise HTTPException(400, "job_target_type_missing")
    # Hedef bulutsa (pCloud, Drive) bu hesabın o türde bir bulut hesabı seçilmiş olmalı
    if job["target_type"] in CLOUD_TYPES and db.scalar(select(CloudAccount.id).where(
            CloudAccount.id == job.get("cloud_account_id"), CloudAccount.account_id == account_id,
            CloudAccount.kind == job["target_type"])) is None:
        raise HTTPException(400, "job_cloud_account_missing")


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
    job.cloud_account_id = body.get("cloud_account_id") if body["target_type"] in CLOUD_TYPES else None


def write_job_channels(db, job_id, body):
    # İşin kanalları: eskiler silinir, gönderilenler yazılır
    db.execute(delete(JobChannel).where(JobChannel.job_id == job_id))
    for channel_id in set(body.get("channel_ids") or []):
        db.add(JobChannel(job_id=job_id, channel_id=channel_id))


@app.post("/jobs", status_code=201)
def add_job(body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: yeni iş -> {"id"}
    with Session() as db, db.begin():
        check_job_body(db, body, account_id)
        job = Job()
        fill_job(job, body)
        db.add(job)
        db.flush()   # işin numarası (id) veritabanından gelsin
        write_job_channels(db, job.id, body)
    return {"id": job.id}


@app.put("/jobs/{job_id}")
def update_job(job_id: int, body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: işi düzenle. Numarası değişmez: açık sorunları, geçmişi ve kanalları işle birlikte kalır.
    with Session() as db, db.begin():
        job = own_job(db, job_id, account_id)
        check_job_body(db, body, account_id)
        old_machine = job.machine_id
        fill_job(job, body)
        if job.machine_id != old_machine:
            # İş başka makineye taşındı: eski makinedeki sorunları, sağlık kaydı ve geçmişi silinir
            db.execute(delete(Problem).where(Problem.job_id == job_id))
            db.execute(delete(JobHealth).where(JobHealth.job_id == job_id))
            db.execute(delete(Run).where(Run.job_id == job_id))
        write_job_channels(db, job_id, body)
    return {"saved": True}


@app.delete("/jobs/{job_id}")
def delete_job(job_id: int, account_id: int = Depends(require_login)):
    # Panel: işi sil. Kanal bağları, sağlık kaydı ve geçmişi CASCADE ile silinir; açık sorunları burada.
    with Session() as db, db.begin():
        own_job(db, job_id, account_id)
        db.execute(delete(Problem).where(Problem.job_id == job_id))
        db.execute(delete(Job).where(Job.id == job_id))
    return {"deleted": True}


@app.post("/status")
def save_status(status: dict = Body(), machine_id: str = Depends(require_machine)):
    # Servis durumunu gönderir; makinenin eski durumunun yerine yazılır.
    # Cevaptaki "remove": panelden kaldır dendi, servis kendini kaldırmalı (önce /machine/remove ile haber verir)
    with Session() as db, db.begin():
        if db.get(Machine, machine_id).state == "deleted":
            return {"saved": False, "remove": True}   # panelden silinmiş: durumu saklanmaz, sadece kaldırılsın
        db.merge(MachineStatus(machine_id=machine_id, updated_at=datetime.now().isoformat(timespec="seconds"),
                               status=status))   # merge: satır varsa güncelle, yoksa ekle
        check_status(db, machine_id, status)   # sorun açıldı / düzeldi mi? (bildirim)
        remove = must_remove(db.get(Machine, machine_id))
    return {"saved": True, "remove": remove}


@app.get("/status")
def get_status(account_id: int = Depends(require_login)):
    # Panel: bu hesabın makinelerinin son durumu.
    # service_state: servisin kendi bildirdiği durum (running / stopped / shutdown) ve ne zamandan beri
    with Session() as db:
        rows = db.execute(select(MachineStatus, Machine.service_state, Machine.service_state_at)
                          .join(Machine, Machine.id == MachineStatus.machine_id)
                          .where(MachineStatus.machine_id.in_(own_machines(account_id)))
                          .order_by(MachineStatus.machine_id)).all()
        return [{"machine_id": row.machine_id, "updated_at": row.updated_at, "status": row.status,
                 "service_state": state, "service_state_at": state_at} for row, state, state_at in rows]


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
    return {"saved": len(entries)}


@app.get("/logs")
def get_logs(machine_id: Optional[str] = None, level: Optional[str] = None, since: Optional[str] = None,
             q: Optional[str] = None, limit: int = 500, account_id: int = Depends(require_login)):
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
    if q:
        # Değerler (dosya yolları, makine adları...) params'ta JSON olarak duruyor; JSON'da \ iki kez yazılır
        query = query.where(or_(cast(Log.params, Text).like("%" + q.replace("\\", "\\\\") + "%"),
                                Log.message.like("%" + q + "%"), Log.code.like("%" + q + "%")))
    query = query.order_by(Log.time.desc(), Log.id.desc()).limit(limit)
    with Session() as db:
        rows = db.execute(query).all()
    return [{"machine_id": entry.machine_id, "machine_name": name, "time": entry.time, "level": entry.level,
             "message": entry.message, "error": entry.error, "code": entry.code, "params": entry.params or {}}
            for entry, name in rows]


# ---------------- Geri yükleme ----------------
# Hedef türü ne olursa olsun aynı akış: istek tabloya yazılır, servis 5 saniyede bir sorar,
# listeyi/dosyayı hedeften alıp API'ye gönderir. API hedef türlerini bilmez, bulut token'ı tutmaz.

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


# Panel
def account_restore(request_id, account_id):
    # Panel sadece kendi hesabının makinelerine ait isteği görebilir
    r = get_restore(request_id)
    with Session() as db:
        own = db.scalar(select(Machine.id).where(Machine.id == r["machine_id"], Machine.account_id == account_id))
    if own is None:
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
    with Session() as db, db.begin():
        add_event(db, account_id, r["machine_id"], "restore", params={"path": r["path"]})
    return FileResponse(path, filename=name, background=BackgroundTask(os.remove, path))


# Servis
def own_request(request_id, machine_id):
    # Servis sadece kendi makinesine ait isteğe cevap verebilir
    if get_restore(request_id)["machine_id"] != machine_id:
        raise HTTPException(403, "restore_request_other_machine")


@app.get("/restore/pending")
def restore_pending(machine_id: str = Depends(require_machine)):
    # Servis: bu makinenin bekleyen istekleri
    with Session() as db:
        rows = db.scalars(select(RestoreRequest).where(RestoreRequest.machine_id == machine_id,
                                                       RestoreRequest.status == "pending").order_by(RestoreRequest.id))
        return [{"id": r.id, "kind": r.kind, "target": r.target, "target_type": r.target_type, "path": r.path}
                for r in rows]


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
OFFLINE_CHECK_SECONDS = 60               # servislerin durumu kaç saniyede bir kontrol edilir (durduruldu, ulaşılamıyor)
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
    if kind == "installed":
        return "event.machine_added"
    if kind == "removed":
        return "event.machine_removed"
    if kind == "removal_waiting":
        return "event.removal_waiting"
    if kind == "killed":
        return "event.service_killed"
    if kind == "force_removed":
        return "event.force_removed"
    if kind.endswith("_ok"):
        return "problem.%s.resolved" % kind[:-3]
    return "problem.%s.title" % kind


def build_mail(kind, machine_name, details, panel_url, params=None, lang=None):
    # Başlık, düz metin ve HTML hâli, hesabın dilinde (lang).
    # details: [(satır adının kodu, değer, yazı tipi sabit genişlikte mi)]; değer dile göre yazılabilir (localize)
    # params: açıklama cümlesindeki değerler ({days} gibi)
    color = MAIL_BLUE if kind.endswith("_ok") or kind in ("installed", "removed") else MAIL_GRAY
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


def notification_failed_log(machine_id, account_id, kind, error, db=None):
    # Gönderilemeyen bildirim o makinenin loglarına ERROR satırı olarak yazılır (kod + değerler).
    # error: bildirim sisteminin hata kodu (invalid_channel, auth_failed ...) -> dil dosyasında notification.error.<kod>
    # db: o an açık bir işlem (transaction) varsa log ona eklenir; yoksa (arka plandaki gönderim) yeni oturum açılır
    log.warning("Bildirim gönderilemedi (%s, %s): %s", machine_id, kind, error)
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


def job_channel_ids(db, machine_id, job_id):
    # Bildirimin gideceği kanallar. job_id varsa o işin kanalları, 0 ise makinenin bütün işlerinin kanalları
    if job_id:
        return list(db.scalars(select(JobChannel.channel_id).where(JobChannel.job_id == job_id)))
    return list(db.scalars(select(JobChannel.channel_id).distinct().join(Job, Job.id == JobChannel.job_id)
                           .where(Job.machine_id == machine_id)))


def notify(db, account_id, machine_id, machine_name, kind, details=(), job_id=0, params=None, to_account=False):
    # Bildirim sistemine mesaj: işin (job_id) ya da makinenin bütün işlerinin kanallarına. Kanal yoksa gönderilmez;
    # to_account: makinenin kendisiyle ilgili bildirimler (durduruldu, ulaşılamıyor...) kanal yoksa hesabın e-postasına.
    # İstek arka planda gönderilir: API'nin cevabı bildirim sistemini beklemesin.
    # Bildirim sistemi kabul etmezse ya da ulaşılamazsa makinenin loglarına yazılır, bildirim tekrar denenmez.
    channel_ids = job_channel_ids(db, machine_id, job_id)
    if not channel_ids:
        if to_account:
            email_account(db, account_id, machine_id, machine_name, kind, list(details), params)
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
    db.add(Event(account_id=account_id, machine_id=machine_id, time=time or datetime.now().isoformat(timespec="seconds"),
                 kind=kind, job=job, params=params or {}))


def open_problem(db, account_id, machine_id, machine_name, kind, job_id, job_text, details, params, service_time=None,
                 to_account=False):
    # Sorun zaten açıksa hiçbir şey yapma (sorun başına tek bildirim).
    # job_id: sorunun işi (makinenin kendisiyle ilgili sorunda 0); job_text: olay akışı için "kaynak -> hedef"
    # details: bildirim için satırlar; params: panel için değerler (panel cümleyi dil dosyasından kurar)
    if db.get(Problem, (machine_id, kind, job_id)) is not None:
        return
    db.add(Problem(machine_id=machine_id, kind=kind, job_id=job_id, opened_at=datetime.now().isoformat(timespec="seconds"),
                   params=params, service_time=service_time))
    notify(db, account_id, machine_id, machine_name, kind, details, job_id, params, to_account)
    add_event(db, account_id, machine_id, "problem", job_text, dict(params, problem=kind))


def close_problem(db, account_id, machine_id, machine_name, kind, job_id, job_text, details):
    # Sorun açıksa kapat ve "düzeldi" bildirimi gönder (sorunun ne kadar sürdüğüyle)
    problem = db.get(Problem, (machine_id, kind, job_id))
    if problem is None:
        return
    db.delete(problem)
    db.flush()
    seconds = (datetime.now() - datetime.fromisoformat(problem.opened_at)).total_seconds()
    notify(db, account_id, machine_id, machine_name, kind + "_ok",
           list(details) + [("mail.row.duration", {"duration": seconds}, False)], job_id,
           to_account=kind in MACHINE_PROBLEMS)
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
    mark_running(db, machine)   # durum gönderiyorsa çalışıyordur (başlarken haber veremediyse de)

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


def check_offline():
    # Eski kural (işin zamanı + 10 dakika) yerine: servis 15 dakikadır haber vermiyorsa ulaşılamıyor (check_service_states)
    check_service_states()


def offline_loop():
    while True:
        time.sleep(OFFLINE_CHECK_SECONDS)
        try:
            check_offline()
        except Exception:
            log.exception("Ulaşılamıyor kontrolü başarısız")
        try:
            remove_expired()
        except Exception:
            log.exception("Süresi dolan oturumlar silinemedi")
        try:
            warn_waiting_removals()
        except Exception:
            log.exception("Bekleyen kaldırma kontrolü başarısız")


REMOVAL_WARN_AFTER = timedelta(hours=24)   # kaldırma bu kadar beklerse hesabın e-postasına bir kere uyarı


def warn_waiting_removals():
    # Panelden kaldır denmiş ama makine 24 saattir gelmemiş: hesabın e-postasına uyarı, loga ve olaylara satır.
    # Panelde satır kırmızı çerçeveyle görünür (removal_warned_at dolu); vazgeçilebilir ya da panelden silinebilir.
    limit = (datetime.now() - REMOVAL_WARN_AFTER).isoformat(timespec="seconds")
    with Session() as db, db.begin():
        machines = db.scalars(select(Machine).where(Machine.state == "removal_pending", Machine.removal_warned_at.is_(None),
                                                    Machine.removal_requested_at <= limit)).all()
        for machine in machines:
            machine.removal_warned_at = datetime.now().isoformat(timespec="seconds")
            requested = datetime.fromisoformat(machine.removal_requested_at)
            add_event_log(db, machine.id, machine.account_id, "log.removal_waiting", {"name": machine.name})
            add_event(db, machine.account_id, machine.id, "removal_waiting")
            email_account(db, machine.account_id, machine.id, machine.name, "removal_waiting",
                          [("mail.row.removal_requested", {"date": requested}, False)])


# ---------------- Genel bakış ----------------
@app.get("/overview")
def overview(day: Optional[str] = None, account_id: int = Depends(require_login)):
    # Panel: açık sorunlar, son 14 günün çalışmaları ve seçilen günün olayları (gün: YYYY-AA-GG, boşsa bugün).
    # "now": API'nin saati; panel "son haber" ve zaman çizelgesini buna göre hesaplar.
    now = datetime.now()
    day = day or now.strftime("%Y-%m-%d")
    since = min((now - timedelta(days=14)).strftime("%Y-%m-%dT00:00:00"), day + "T00:00:00")   # 14 gün ya da seçilen gün
    with Session() as db:
        problems = db.execute(
            select(Problem, Machine.name, Job).join(Machine, Machine.id == Problem.machine_id)
            .outerjoin(Job, Job.id == Problem.job_id)
            .where(Machine.account_id == account_id).order_by(Problem.opened_at)).all()
        runs = db.scalars(select(Run).where(Run.machine_id.in_(own_machines(account_id)), Run.finished >= since)
                          .order_by(Run.finished)).all()
        events = db.execute(
            select(Event, Machine.name).outerjoin(Machine, Machine.id == Event.machine_id)
            .where(Event.account_id == account_id, Event.time >= day + "T00:00:00", Event.time < day + "T99")
            .order_by(Event.time.desc(), Event.id.desc())).all()
    return {
        "now": now.isoformat(timespec="seconds"),
        # job: işin şu anki "kaynak -> hedef" yazısı (makinenin kendisiyle ilgili sorunda boş)
        "problems": [{"machine_id": p.machine_id, "machine_name": name, "kind": p.kind, "job_id": p.job_id,
                      "job": job.source + " -> " + job.target if job else "", "opened_at": p.opened_at,
                      "params": p.params or {}} for p, name, job in problems],
        "runs": [{"machine_id": r.machine_id, "job_id": r.job_id, "started": r.started, "finished": r.finished,
                  "files": r.files, "failed": r.failed} for r in runs],
        "events": [{"machine_id": e.machine_id, "machine_name": name, "time": e.time, "kind": e.kind, "job": e.job,
                    "params": e.params or {}} for e, name in events],
    }


# ---------------- Ayarlar ----------------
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
                "sessions": sessions, "trusted_devices": devices, "language": account_language(db, account_id)}


@app.put("/account/language")
def set_language(body: dict = Body(), account_id: int = Depends(require_login)):
    # Panel: Body {"language": "tr"} -> panelin ve bu hesaba giden e-postaların dili
    code = body.get("language")
    if code not in languages():
        raise HTTPException(400, "invalid_language")
    with Session() as db, db.begin():
        db.get(Account, account_id).language = code
    return {"language": code}


@app.put("/account/password")
def change_password(body: dict = Body(), session: Optional[str] = Cookie(None)):
    # Panel: Body {"current", "new"}. Mevcut şifre doğru olmalı; yeni şifre en az 8 karakter.
    # Başarılı olursa bu hesabın diğer açık oturumları kapatılır (bu oturum açık kalır).
    account_id = require_login(session)
    now = datetime.now()
    if PASSWORD_BLOCKED.get(account_id, now) > now:
        raise blocked(PASSWORD_BLOCKED[account_id], now)
    current, new = body.get("current"), body.get("new")
    if not isinstance(current, str) or not isinstance(new, str):
        raise HTTPException(400, "password_not_text")
    with Session() as db, db.begin():
        account = db.get(Account, account_id)
        if not hmac.compare_digest(password_hash(current, account.salt, account.iterations), account.hash):
            fails = [t for t in PASSWORD_FAILS.get(account_id, []) if now - t < LOGIN_FAIL_WINDOW] + [now]
            if len(fails) >= LOGIN_MAX_FAILS:
                PASSWORD_BLOCKED[account_id] = now + LOGIN_BLOCK
                PASSWORD_FAILS[account_id] = []
                raise blocked(PASSWORD_BLOCKED[account_id], now)
            PASSWORD_FAILS[account_id] = fails
            raise wrong("wrong_current_password", LOGIN_MAX_FAILS - len(fails))
        PASSWORD_FAILS.pop(account_id, None)   # mevcut şifre doğru: sayaç sıfırlanır
        if len(new) < PASSWORD_MIN_LENGTH:
            raise HTTPException(400, "new_password_too_short")
        for name, value in new_password_fields(new).items():
            setattr(account, name, value)
        # Bu hesabın diğer oturumları kapanır (bu oturum açık kalır)
        db.execute(delete(LoginSession).where(LoginSession.account_id == account_id,
                                              LoginSession.token_hash != token_hash(session)))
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
    with Session() as db, db.begin():
        db.execute(delete(JobChannel).where(
            JobChannel.channel_id == channel_id,
            JobChannel.job_id.in_(select(Job.id).where(Job.machine_id.in_(own_machines(account_id))))))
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
        with Session() as db:
            machine = db.get(Machine, machine_id)
        notification_failed_log(machine_id, machine.account_id if machine else None, kind, result.get("error") or "unknown")
    return {"received": True}