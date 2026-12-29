import hashlib
import importlib
import json
import logging
import lzma
import os
import platform
import random
import re
import secrets
import shutil
import socket
import ssl
import stat
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import websocket   # websocket-client: sunucudan anlık haber (zil)

import base64
import ctypes
import glob
import subprocess
import winreg

import servicemanager
import win32crypt
import win32event
import win32service
import win32serviceutil

# Servisin klasörleri:
# - BASE_DIR: programın kendisi (kurulumda C:\Program Files\SuperBackup). Nuitka ile derlenmiş: kod makine koduna
#   çevrilmiş, klasörde .py dosyası yok; hedef türleri (targets) de programın içinde.
# - DATA_DIR: makineye özel bütün veriler (kimlik, ayarlar, durum, geçmiş, loglar; bulut token'ları sunucuda):
#   C:\ProgramData\SuperBackup. Bu klasöre sadece SYSTEM (yani bu servis) girebilir; servis her açılışta
#   izinleri böyle ayarlar. Kullanıcılar da yöneticiler de klasörü açamaz.
# python service.py ile çalıştırılıyorsa (geliştirirken) ikisi de service.py'nin klasörü.
# Derlenmiş mi: Nuitka derlediği koda __compiled__ koyar (PyInstaller sys.frozen koyardı)
INSTALLED = "__compiled__" in globals() or getattr(sys, "frozen", False)
if INSTALLED:
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    DATA_DIR = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "SuperBackup")
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    DATA_DIR = BASE_DIR
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
MACHINE_PATH = os.path.join(DATA_DIR, "machine.json")   # API'nin verdiği kimlik: id + gizli anahtar
ENROLL_PATH = os.path.join(DATA_DIR, "enroll.json")   # kurulumun bıraktığı kurulum kodu: {"code"}; kayıttan sonra silinir
# Kurulum DATA_DIR'e yazamaz: dosyaları BASE_DIR'e bırakır, servis açılınca DATA_DIR'e taşır (kapıdaki görevliye
# bırakılan bavul gibi). Taşınan dosya BASE_DIR'den silinir.
HANDOFF_FILES = ("server.json", "enroll.json")
# Kaldırıcının bıraktığı not: servis bunu görünce DATA_DIR'i siler (kaldırıcı oraya giremez)
UNINSTALL_FLAG = os.path.join(BASE_DIR, "uninstall.flag")   # kaldırıcının notu (içinde kaldırma kodu)
UPDATE_FLAG = os.path.join(BASE_DIR, "update.flag")         # kurulumun güncelleme notu: durdurma "elle" sayılmasın
PANEL_REMOVAL_FLAG = os.path.join(DATA_DIR, "panel-removal")  # panelden kaldırma: kaldırıcı kod sormasın
RUNNING_FLAG = os.path.join(DATA_DIR, "running.flag")       # servis çalışıyor; düzgün kapanınca silinir

# Geliştirirken targets/ klasörü service.py'nin yanında; servis hangi klasörde çalışırsa çalışsın bulunabilsin.
# Derlenmişte targets programın içinde; klasöre bakılmaz (oraya konan .py dosyası da yüklenmez).
if not INSTALLED:
    sys.path.insert(0, BASE_DIR)
STATE_PATH = os.path.join(DATA_DIR, "state.json")
STATUS_PATH = os.path.join(DATA_DIR, "status.json")
HISTORY_PATH = os.path.join(DATA_DIR, "history.json")
TEMP_SUFFIX = ".bksvc.part"   # servisin geçici dosyalarının uzantısı; taramada atlanır
WORKERS = 4
CHUNK_SIZE = 8 * 1024 * 1024   # 8 MB: dosyalar bu büyüklükte parçalarla okunur ve yazılır
DEFAULT_RETRY = {"count": 3, "delay": 60}   # 3 kez, 60 saniye arayla
ACCESS_RECHECK = 60   # kaynak/hedef izin sorunu varsa kaç saniyede bir tekrar bakılacak
# API'nin adresi DATA_DIR'deki server.json'da: {"api_url": "https://..."} (servis açılırken okunur: load_api_url)
SERVER_PATH = os.path.join(DATA_DIR, "server.json")
API_URL = None
API_CHECK_SECONDS = 30                    # API'ye kaç saniyede bir sorulacak
STATUS_REPORT_SECONDS = 5                 # durum (sonuçlar ve ilerleme) ve yeni loglar API'ye kaç saniyede bir gönderilecek
# Sunucudan anlık haber (WebSocket "zil"): bağlıyken işler ve geri yüklemeler zil çalınca hemen alınır, ayrıca kaçan
# bir haber için SAFETY_CHECK_SECONDS'ta bir tek istekle (/machine/sync) sorulur. Bağlı değilken eskisi gibi API_CHECK_SECONDS / STATUS_REPORT_SECONDS.
SAFETY_CHECK_SECONDS = 300
WS_PING_SECONDS = 30                      # bağlantı açıkken kaç saniyede bir "ping" gönderilecek (sunucu "pong" der)
WS_DEAD_SECONDS = 90                      # sunucudan bu kadar saniye hiçbir şey gelmezse bağlantı ölü sayılır
WS_RETRY_MAX = 60                         # yeniden bağlanma beklemesi 1, 2, 4... saniye, en fazla bu kadar (+ rastgele pay)
CHECKPOINT_SECONDS = 60                   # yedek sürerken yedeklenen dosyalar kaç saniyede bir diske yazılacak
# Yedek sürerken servis durursa (bilgisayar kapandı, elektrik gitti, çöktü) açılınca kaldığı yerden devam eder; ama
# kesintinin üzerinden bu kadar zaman geçtiyse (ya da bir sonraki yedeğin zamanı geldiyse) yarım yedek bırakılır
# ("Incomplete") ve yeni yedek başlar: saatler sonra kopyalanan dosyalar eski tarihli yedeğin içine girmesin.
RESUME_WINDOW = timedelta(hours=12)
# Katalog (Geri yükle için yedekteki dosyalar) sunucuya parça parça gider: bir istekte en fazla bu kadar dosya. Yoksa çok
# dosyalı yedeklerde istek sunucunun sınırına (nginx 10 MB, ~85.000 dosya) takılır ve yedek Geri yükle'de görünmez.
CATALOG_CHUNK = 10000
PENDING_LOGS_MAX = 5000                   # API'ye gönderilmeyi bekleyen en fazla log satırı
# API'ye HTTPS ile bağlanırken bilgisayarın güvendiği sertifika otoritelerini kullan (sunucuda Let's Encrypt)
API_SSL = ssl.create_default_context()
LOG_NAME_RE = re.compile(r"^log_(\d{4}-\d{2}-\d{2})\.jsonl$")

# config.json'daki "settings" bölümünde yazılmayan ayarlar için varsayılanlar
DEFAULT_SETTINGS = {
    "log_dir": "logs",            # log klasörü (göreli ise DATA_DIR'in içinde: sadece SYSTEM girebilir)
    "log_retention_days": 30,     # kaç günlük log tutulacak (0 = hiç silme)
    "history_max": 1000,          # history.json'da tutulacak son biten dosya sayısı
    "min_free_mb": 100            # hedef diskte her zaman boş bırakılacak alan
}


# Windows'ta 260 karakter sınırını aşmak için uzun yol öneki (\\?\)
if os.name == "nt":
    def lp(path):
        path = os.path.abspath(path)
        if path.startswith("\\\\?\\"):
            return path
        if path.startswith("\\\\"):                 # ağ yolu: \\sunucu\paylasim
            return "\\\\?\\UNC\\" + path[2:]
        return "\\\\?\\" + path

    def unlp(path):
        if path.startswith("\\\\?\\UNC\\"):
            return "\\\\" + path[8:]
        if path.startswith("\\\\?\\"):
            return path[4:]
        return path
else:
    def lp(path):
        return os.path.abspath(path)

    def unlp(path):
        return path


class JsonFormatter(logging.Formatter):
    """Log satırı: zaman, seviye, kod ve değerler (cümle yok; cümleyi panel API'deki dil dosyasından kurar)."""
    def format(self, record):
        entry = {
            "time": datetime.fromtimestamp(record.created).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "code": record.msg,
            "params": getattr(record, "params", {})
        }
        if record.exc_info:
            entry["error"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False, default=str)


class ApiLogHandler(logging.Handler):
    """Log satırlarını, API'ye gönderilmek üzere hafızada biriktirir."""

    def __init__(self):
        super().__init__()
        self.pending = deque(maxlen=PENDING_LOGS_MAX)   # API'ye ulaşılamazsa en eskiler atılır

    def emit(self, record):
        try:
            self.pending.append(json.loads(self.format(record)))
        except Exception:
            self.handleError(record)


class DailyJsonHandler(logging.Handler):
    """Her gün için ayrı log dosyası (logs/log_2026-11-15.jsonl); eski günleri siler."""

    def __init__(self, folder, retention_days):
        super().__init__()
        self.folder = folder
        self.retention_days = retention_days
        self.day = None
        self.stream = None

    def _open(self, day):
        if self.stream:
            self.stream.close()
        os.makedirs(self.folder, exist_ok=True)
        self.stream = open(os.path.join(self.folder, "log_%s.jsonl" % day), "a", encoding="utf-8")
        self.day = day
        self._cleanup(day)

    def _cleanup(self, today):
        if not self.retention_days:
            return
        # Bugün dahil son retention_days günü tut, daha eskileri sil
        limit = date.fromisoformat(today) - timedelta(days=self.retention_days)
        for name in os.listdir(self.folder):
            match = LOG_NAME_RE.match(name)
            if match and date.fromisoformat(match.group(1)) <= limit:
                try:
                    os.remove(os.path.join(self.folder, name))
                except OSError:
                    pass

    def emit(self, record):
        try:
            day = datetime.fromtimestamp(record.created).date().isoformat()
            if day != self.day:
                self._open(day)   # gün değişti: yeni dosyaya geç
            self.stream.write(encrypt_line(self.format(record)) + "\n")   # her satır ayrı şifreli
            self.stream.flush()
        except Exception:
            self.handleError(record)

    def close(self):
        if self.stream:
            self.stream.close()
            self.stream = None
        super().close()


_logger = logging.getLogger("SuperBackup")
_logger.setLevel(logging.INFO)
_logger.propagate = False


class CodeLogger:
    """Loga cümle değil kod + değerler yazılır: log.info("log.copy_cancelled", path=path).
    Hem makinedeki log dosyasına hem API'ye bu gider; cümleyi panel dil dosyasından kurar.
    (code'dan sonraki "/": değerlerden birinin adı da "code" olabilsin, örn. eşleştirme kodu)"""

    def __init__(self, logger):
        self.logger = logger

    def info(self, code, /, **params):
        self.logger.info(code, extra={"params": params})

    def warning(self, code, /, **params):
        self.logger.warning(code, extra={"params": params})

    def error(self, code, /, **params):
        self.logger.error(code, extra={"params": params})

    def exception(self, code, /, **params):
        self.logger.error(code, exc_info=True, extra={"params": params})


log = CodeLogger(_logger)


class ServiceError(Exception):
    """Servisin kendi hataları: cümle değil kod + değerler (cümleyi API'deki dil dosyası kurar)."""

    def __init__(self, code, /, **params):
        super().__init__(code)
        self.code = code
        self.params = params


def err(code, /, **params):
    """Kontrol fonksiyonlarının (validate, check ...) döndürdüğü hata: {"code", "params"}."""
    return {"code": code, "params": params}


def error_info(error):
    """Bir hatanın loga ve API'ye giden hali: {"code", "params"}.
    Kendi hatalarımız (code + params taşıyan) olduğu gibi; işletim sistemi hatası errno'suyla
    (dil dosyasında karşılığı varsa o yazılır); geri kalanlar hatanın kendi yazısıyla gider."""
    if isinstance(getattr(error, "code", None), str) and isinstance(getattr(error, "params", None), dict):
        return {"code": error.code, "params": error.params}
    if isinstance(error, urllib.error.URLError) and isinstance(error.reason, OSError):
        # Bağlantı hatası: asıl sebebin numarası gider (Windows'un kendi dilindeki yazısı yerine panelin dilinde)
        error = error.reason
    # Windows ağ hataları (WinError 10000+) kendi numarasıyla (errno'su bazen farklı eşlenir)
    number = error.winerror if getattr(error, "winerror", None) and error.winerror >= 10000 else getattr(error, "errno", None)
    if isinstance(error, OSError) and number:
        return {"code": "error.os", "params": {"errno": number, "path": error.filename, "text": str(error)}}
    return {"code": "error.text", "params": {"text": str(error)}}

settings = dict(DEFAULT_SETTINGS)
log_settings = None    # şu an kullanılan (log klasörü, saklama günü)
min_free_bytes = DEFAULT_SETTINGS["min_free_mb"] * 1024 * 1024


def apply_log_settings():
    """Log klasörü ya da saklama süresi değiştiyse log dosyasını yeniden ayarlar."""
    global log_settings
    folder = settings["log_dir"]
    if not os.path.isabs(folder):
        folder = os.path.join(DATA_DIR, folder)
    wanted = (folder, settings["log_retention_days"])
    if wanted == log_settings:
        return

    handler = DailyJsonHandler(folder, settings["log_retention_days"])
    handler.setFormatter(JsonFormatter())
    for old in list(_logger.handlers):
        if isinstance(old, DailyJsonHandler):   # API'ye giden log kuyruğuna dokunma
            _logger.removeHandler(old)
            old.close()
    _logger.addHandler(handler)
    log_settings = wanted


# Config okunana kadar varsayılan ayarlarla logla. Kurulum ve kaldırma komutlarında (yönetici olarak, exe install /
# remove ...) log açılmaz: log klasörü DATA_DIR'de ve oraya sadece SYSTEM girebilir.
if not (INSTALLED and len(sys.argv) > 1):
    apply_log_settings()

# Log satırları dosyaya yazılırken bir kopyası da API'ye gönderilmek üzere biriktirilir
api_log_handler = ApiLogHandler()
api_log_handler.setFormatter(JsonFormatter())
_logger.addHandler(api_log_handler)

DAYS = ["pzt", "sal", "car", "per", "cum", "cmt", "paz"]
SCHEDULE_TYPES = ["daily", "weekly", "interval"]
MODES = ["copy", "move"]
COMPRESSIONS = ["none", "zip", "7z"]   # none: dosyalar olduğu gibi; zip / 7z: o biçimde olmayan her dosya ayrı ayrı sıkıştırılır   # copy: kaynak kalır; move: dosya hedefte doğrulandıktan sonra kaynaktan silinir
BACKUP_TYPES = ["full", "incremental"]   # full: her çalışmada bütün dosyalar; incremental: daha önce yedeklenmemiş (yeni/değişmiş) dosyalar
FOLDER_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$")   # FOLDER_FORMAT'ın ürettiği ad
FOLDER_FORMAT = "%Y-%m-%d_%H-%M-%S"   # her çalışma hedefte bu adla bir klasöre yazılır, örn. 2026-11-23_02-00-00
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")   # HH:MM, örn. 03:00

jobs = []            # config'teki geçerli işler
config_mtime = None  # config'in en son okunduğu andaki değiştirilme zamanı
config_errors = []   # config'teki hatalı kayıtlar (status.json'da gösterilir)

last_runs = {}   # (source, target) -> işin son çalıştığı zaman
last_schedules = {}   # (source, target) -> iş son çalıştığında zamanlaması neydi
unfinished = {}   # (source, target) -> {"folder", "started", "total"}: başlamış ama henüz bitmemiş çalışma

running = {}                      # (source, target) -> {"pending", "failed_paths", "retries_left"}
retries = {}                      # (source, target) -> {"paths", "at", "left"}: bekleyen yeniden denemeler
catalog_sent = {}                 # (source, target) -> {kaynağa göre yol: [tarih klasörü, zip'li mi, boyut, değişme zamanı]}:
                                  #   katalogda (sunucuda) kaynağın son bilinen hali; yeni yedekte farkı gönderilir
catalog_queue = {}                # (source, target) -> [katalog kaydı]: henüz sunucuya gönderilemeyenler (sırayla gider)
retention_checks = set()          # (source, target): yedek bitti ama kaynakta değişiklik yok -> "son N yedek" yine sorulsun
backed_up = {}                    # (source, target) -> {dosya yolu: [boyut, değişme zamanı, tarih klasörü, zip'li mi,
                                  #   kaynağın SHA-256'sı, hedefteki dosyanın hash'i (türü hedefe göre)]}: başarıyla yedeklenen dosyalar
active = {}                       # (iş, dosya yolu) -> şu an kopyalanan dosyanın bilgisi
history = deque(maxlen=DEFAULT_SETTINGS["history_max"])   # biten dosyalar; dolunca en eskisi atılır
history_dirty = False             # history değişti mi, dosyaya yazılması gerekiyor mu?
last_errors = {}                  # (source, target) -> işin son hata mesajı
access_problems = {}              # (source, target) -> {"error", "next_check"}: izin sorunu olan işler
reserved = {}                     # disk -> şu an yazılan dosyalar için ayrılmış bayt
space_lock = threading.Lock()     # boş alan hesabına aynı anda tek thread dokunsun
running_lock = threading.Lock()   # ortak verilere aynı anda tek thread dokunsun
state_lock = threading.Lock()     # state.json'a aynı anda tek thread yazsın
stopping = threading.Event()      # servis durduruluyor mu?
ws_connected = threading.Event()  # sunucuya WebSocket ile bağlı mı (zil duyulabiliyor mu)
jobs_changed = threading.Event()  # zil: işler değişti, ana döngü hemen API'den alsın
restore_waiting = threading.Event()   # zil: geri yükleme / silme isteği ya da klasör kontrolü var
status_resend = threading.Event()   # yeni bağlanıldı: durum değişmemiş olsa da bir kez tam gönderilsin
remove_check = threading.Event()    # zil: makine panelden kaldırıldı, durum normal istekle gönderilsin
ws_conn = None                    # açık WebSocket bağlantısı (yoksa None)
ws_sent_status = None             # WebSocket'ten en son gönderilen durum (updated hariç): aynıysa tekrar gitmez
last_api_check = 0                # API'ye en son ne zaman soruldu
last_status_report = 0            # durum API'ye en son ne zaman gönderildi
last_checkpoint = 0               # yedeklenen dosyalar en son ne zaman diske yazıldı (yedek sürerken)
last_results = {}                 # (source, target) -> işin son çalışmasının sonucu
job_owners = {}                   # (source, target) -> [iş numarası, hedef türü]: bu kayıtlar hangi işe ait.
                                  # Aynı kaynak ve hedef klasörle başka bir iş gelirse (eski iş silinip yenisi açıldı
                                  # ya da hedef türü değişti) kayıtlar sıfırlanır: yeni iş eskisinin yedeklerini devralmaz
state_loaded = False              # state.json okundu mu (okunmadan kayıtlara dokunulmaz, dosyanın üstüne yazılmaz)
api_error = False                 # API'ye ulaşılamadığı zaten loglandı mı?
machine = None                    # bu makinenin API'deki kimliği: {"id", "secret"}; henüz yoksa None
register_error = False            # kayıt hatası zaten loglandı mı?


def machine_headers(content_type="application/json"):
    """API'ye giden her isteğe eklenen kimlik: makinenin id'si ve gizli anahtarı."""
    return {"Content-Type": content_type,
            "X-Machine-Id": machine["id"],
            "X-Machine-Secret": machine["secret"]}


def register_machine():
    """Makinenin API'deki kimliğini (id + gizli anahtar) hazırlar.
    machine.json varsa kimlik oradan okunur. Yoksa kurulumun yazdığı enroll.json'daki kurulum koduyla
    API'ye kaydolunur: makine kodun hesabına eklenir, kimlik machine.json'a yazılır, enroll.json silinir.
    API'ye ulaşılamazsa bir sonraki API kontrolünde tekrar denenir."""
    global machine, register_error
    if os.path.exists(MACHINE_PATH):
        try:
            machine = read_json(MACHINE_PATH)
        except (OSError, ValueError) as error:
            if not register_error:
                log.error("log.machine_file_unreadable", error=error_info(error))
                register_error = True
        return

    try:
        code = read_json(ENROLL_PATH)["code"]
    except (OSError, ValueError, KeyError):
        if not register_error:
            log.error("log.enroll_missing")   # kurulum kodu yok: kurulum yeniden çalıştırılmalı
            register_error = True
        return

    request = urllib.request.Request(
        API_URL + "/machines/enroll",
        data=json.dumps({"code": code, "hostname": socket.gethostname()}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=5, context=API_SSL) as response:
            answer = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if not register_error:
            if error.code == 400:
                log.error("log.enroll_invalid")   # kod yanlış, süresi dolmuş ya da iptal edilmiş
            else:
                log.error("log.register_failed", error=error_info(error))
            register_error = True
        return
    except (OSError, ValueError) as error:
        if not register_error:
            log.error("log.register_failed", error=error_info(error))
            register_error = True
        return

    machine = {"id": answer["id"], "secret": answer["secret"]}
    write_json(MACHINE_PATH, machine)
    os.remove(ENROLL_PATH)
    register_error = False
    log.info("log.enrolled", name=answer["name"])


def sync_from_api(sync=False):
    """API'deki işleri alır; config.json'dakilerden farklıysa config.json'ı günceller.
    config.json değişince reload_config() yeni işleri kendisi okur.
    sync=True: WebSocket bağlıyken 5 dakikalık sigorta. İşler, bekleyen geri yüklemeler ve klasör kontrolleri tek
    istekte gelir (/machine/sync); bekleyen varsa geri yükleme thread'i uyandırılır (o kendi isteğiyle alır)."""
    global api_error
    if machine is None:
        return   # henüz kimlik yok (API'ye kaydolunamadı): register_machine() tekrar deneyecek

    # Sadece bu makinenin işlerini iste: API makineyi kimlik başlıklarından tanır
    request = urllib.request.Request(API_URL + ("/machine/sync" if sync else "/jobs"), headers=machine_headers())
    try:
        with urllib.request.urlopen(request, timeout=5, context=API_SSL) as response:
            api_jobs = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as error:
        if sync and isinstance(error, urllib.error.HTTPError) and error.code == 404:
            restore_waiting.set()   # eski API: /machine/sync yok, eskisi gibi ayrı ayrı sorulur
            return sync_from_api()
        if not api_error:
            log.error("log.api_unreachable", error=error_info(error))
            api_error = True
        return

    global last_contact
    last_contact = now_text()   # tepsi ikonunun About penceresinde "son bağlantı"
    if api_error:
        log.info("log.api_reachable")
        api_error = False

    try:
        config = read_config()
    except (OSError, ValueError):
        config = {}
    if not isinstance(config, dict):
        config = {}

    if sync:
        if not isinstance(api_jobs, dict) or not isinstance(api_jobs.get("jobs"), list):
            return   # beklenmeyen cevap: işlere dokunulmaz
        if api_jobs.get("restores") or api_jobs.get("path_checks"):
            restore_waiting.set()   # kaçan zil: bekleyen geri yükleme / klasör kontrolü var
        versions = api_jobs.get("versions")
        if isinstance(versions, dict) and newer_version(versions.get(UPDATE_OS)):
            update_wanted.set()   # kaçan "update" zili: yeni sürüm var
        api_jobs = api_jobs["jobs"]

    if config.get("jobs") == api_jobs:
        return   # değişiklik yok

    config["jobs"] = api_jobs   # sadece işler değişir, settings olduğu gibi kalır
    write_json(CONFIG_PATH, config)
    log.info("log.jobs_updated", count=len(api_jobs))


def read_config():
    return read_json(CONFIG_PATH)


def now_text():
    return datetime.now().isoformat(timespec="seconds")


# ---------------- Şifreleme (Windows DPAPI) ----------------
# DATA_DIR'deki bütün dosyalar (kimlik, ayarlar, durum, geçmiş, loglar) şifreli yazılır. Anahtarı Windows
# tutar ve SYSTEM hesabına bağlıdır: şifreyi sadece bu makinedeki SYSTEM (yani servis) çözebilir. Dosya başka bir
# bilgisayara kopyalanırsa hiç açılmaz. Geliştirirken (python service.py) şifreleme yok.
ENCRYPTED_MARK = b"SUPERBACKUP-DPAPI-1\n"   # şifreli dosyanın başı: şifresiz dosyadan ayırmak için
ENTROPY = b"SuperBackup"                    # ek anahtar: SYSTEM'de çalışan başka bir program da kendiliğinden çözemesin
UI_FORBIDDEN = 0x1                          # CRYPTPROTECT_UI_FORBIDDEN: servis ekrana bir şey soramaz


def encrypt(data):
    if not INSTALLED:
        return data
    return ENCRYPTED_MARK + win32crypt.CryptProtectData(data, None, ENTROPY, None, None, UI_FORBIDDEN)


def decrypt(raw):
    """Şifresiz dosya da okunur (kurulumun bıraktığı, elle konan ya da eski sürümden kalan); servis açılırken
    seal_files() onları şifreler."""
    if raw.startswith(ENCRYPTED_MARK):
        return win32crypt.CryptUnprotectData(raw[len(ENCRYPTED_MARK):], ENTROPY, None, None, UI_FORBIDDEN)[1]
    return raw


def read_file(path):
    with open(path, "rb") as f:
        return decrypt(f.read())


def write_file(path, data):
    """Şifreleyip önce geçici dosyaya yazar, sonra tek adımda yerine koyar; yarım dosya oluşmaz."""
    temp_path = path + ".tmp"
    with open(temp_path, "wb") as f:
        f.write(encrypt(data))
    os.replace(temp_path, path)


def read_json(path):
    return json.loads(read_file(path).decode("utf-8-sig"))


def write_json(path, data):
    write_file(path, json.dumps(data, ensure_ascii=False, indent=4).encode("utf-8"))


def encrypt_line(text):
    """Log dosyasının bir satırı: şifreli hali tek satır olsun diye base64'e çevrilir."""
    if not INSTALLED:
        return text
    return base64.b64encode(encrypt(text.encode("utf-8"))).decode("ascii")


def seal_files():
    """DATA_DIR'de şifresiz kalmış .json dosyalarını (kurulumun bıraktığı, eski sürümden
    taşınanlar) şifreler. Servis her açılışta çağırır."""
    if not INSTALLED:
        return
    for name in os.listdir(DATA_DIR):
        path = os.path.join(DATA_DIR, name)
        if not name.endswith(".json") or not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as f:
                raw = f.read()
            if not raw.startswith(ENCRYPTED_MARK):
                write_file(path, raw)
        except OSError as error:
            log.error("log.encrypt_failed", path=path, error=error_info(error))


# Yedeklenen her dosyanın kaydı bu günlüğe de tek satır eklenir. Ani kesintide (elektrik, çökme) state.json'daki son
# kayıttan sonra yedeklenenler de bilinsin: devam ederken tekrar kopyalanmasınlar, yarım bırakılan yedekte görünsünler.
# Taşı'da satır, dosya kaynaktan silinmeden önce diske işlenir (fsync): yoksa hedefte duran ama Geri yükle'de görünmeyen
# dosyalar olurdu. state.json yazılınca günlük boşaltılır; servis açılınca okunup kayıtlara eklenir.
JOURNAL_PATH = os.path.join(os.path.dirname(STATE_PATH), "backed_up.journal")
journal_lock = threading.Lock()


def journal_record(key, path, record, sync):
    line = encrypt_line(json.dumps({"k": state_key(key), "p": path, "r": record}, ensure_ascii=False))
    with journal_lock:
        with open(JOURNAL_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            if sync:
                os.fsync(f.fileno())


def replay_journal():
    """Servis açılırken: günlükteki (state.json'a yazılamadan kalmış) yedekleme kayıtlarını kayıtlara ekler."""
    for name in (JOURNAL_PATH + ".old", JOURNAL_PATH):
        try:
            with open(name, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                raw = line.encode("ascii")
                try:
                    raw = decrypt(base64.b64decode(raw, validate=True))
                except ValueError:
                    pass   # şifresiz satır (geliştirirken)
                entry = json.loads(raw.decode("utf-8"))
                source, _, target = entry["k"].partition("|")
                backed_up.setdefault((source, target), {})[entry["p"]] = list(entry["r"])
            except Exception:
                continue   # yarım yazılmış son satır (kesinti tam o anda)


def state_key(key):
    # JSON'da anahtar metin olmak zorunda: ("C:\\A", "D:\\A") -> "C:\\A|D:\\A"
    return key[0] + "|" + key[1]


def load_state():
    """Servis açılırken son çalışma zamanlarını ve bekleyen yeniden denemeleri state.json'dan okur;
    sonra kayıtları şimdiki işlere bağlar (claim_state)."""
    global state_loaded
    try:
        data = read_json(STATE_PATH)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as error:
        log.error("log.state_unreadable", error=error_info(error))
        data = {}

    for text_key, entry in data.items():
        source, _, target = text_key.partition("|")
        key = (source, target)
        try:
            if isinstance(entry, str):
                entry = {"last_run": entry}   # eski biçim: sadece son çalışma zamanı

            if entry.get("last_run"):
                last_runs[key] = datetime.fromisoformat(entry["last_run"])
            if entry.get("schedule"):
                last_schedules[key] = entry["schedule"]
            if entry.get("files"):
                backed_up[key] = {path: list(value) for path, value in entry["files"].items()}
            if entry.get("catalog"):
                catalog_sent[key] = {path: list(value) for path, value in entry["catalog"].items()}
            if entry.get("catalog_queue"):
                catalog_queue[key] = list(entry["catalog_queue"])
            if entry.get("result"):
                last_results[key] = dict(entry["result"])
            if entry.get("job"):
                job_owners[key] = list(entry["job"])
            if entry.get("unfinished"):
                unfinished[key] = dict(entry["unfinished"])

            retry = entry.get("retry")
            if retry:
                retries[key] = {
                    "paths": list(retry["paths"]),
                    "at": datetime.fromisoformat(retry["at"]).timestamp(),
                    "left": int(retry["left"]),
                    "folder": retry.get("folder")
                }
        except (TypeError, ValueError, KeyError, AttributeError):
            log.error("log.state_bad_entry", key=text_key)
    replay_journal()
    state_loaded = True
    claim_state(jobs)
    save_state()   # günlükten eklenenler state.json'a yazılır, günlük boşalır


def save_state():
    """Son çalışma zamanlarını ve bekleyen yeniden denemeleri state.json'a yazar."""
    with running_lock:
        # Taşı günlüğü: bu andan önceki satırlar bu kayda giriyor; sonrakiler yeni günlüğe yazılır
        with journal_lock:
            if os.path.exists(JOURNAL_PATH):
                os.replace(JOURNAL_PATH, JOURNAL_PATH + ".old")
        data = {}
        for key in (set(last_runs) | set(retries) | set(backed_up) | set(catalog_sent) | set(catalog_queue)
                    | set(last_results) | set(job_owners) | set(unfinished)):
            last_run = last_runs.get(key)
            retry = retries.get(key)
            data[state_key(key)] = {
                "last_run": last_run.isoformat(timespec="seconds") if last_run else None,
                "schedule": last_schedules.get(key),
                "files": backed_up.get(key),
                "catalog": catalog_sent.get(key),
                "catalog_queue": catalog_queue.get(key) or None,
                "result": last_results.get(key),   # son çalışmanın sonucu: servis yeniden başlayınca panelde kaybolmasın
                "job": job_owners.get(key),        # bu kayıtların ait olduğu iş (numara, hedef türü)
                "unfinished": unfinished.get(key),   # yarım kalan çalışma (servis durdu): açılınca devam edilir
                "retry": {
                    "paths": list(retry["paths"]),
                    "at": datetime.fromtimestamp(retry["at"]).isoformat(timespec="seconds"),
                    "left": retry["left"],
                    "folder": retry.get("folder")
                } if retry else None
            }

        # Kopya: yazılırken yedek sürüyor olabilir (kayıtlar değişirken yazmak hata verir)
        data = json.loads(json.dumps(data, ensure_ascii=False))

    with state_lock:
        try:
            write_json(STATE_PATH, data)
        except OSError as error:
            log.error("log.state_unwritable", error=error_info(error))
            return   # günlük silinmez: servis açılınca okunur
        try:
            os.remove(JOURNAL_PATH + ".old")
        except OSError:
            pass


def norm_path(path):
    # Yolları karşılaştırılabilir hale getir: tam yol, Windows'ta küçük harf, sonda \ olmadan
    return os.path.normcase(os.path.abspath(path)).rstrip("\\/")


def validate_job(item):
    """İş geçerliyse None, değilse hata ({"code", "params"}) döndürür."""
    if not isinstance(item, dict):
        return err("error.job_not_object")

    for field in ("source", "target"):
        if not isinstance(item.get(field), str) or not item[field].strip():
            return err("error.field_missing", field=field)

    # Hedef türü yazılmamışsa yerel klasör kabul edilir
    target_type = item.get("target_type")
    if target_type not in available_target_types():
        return err("error.invalid_target_type", value=repr(target_type), valid=", ".join(available_target_types()))

    # İşlem yazılmamışsa kopyalama kabul edilir
    mode = item.get("mode", "copy")
    if mode not in MODES:
        return err("error.invalid_mode", value=repr(mode), valid=", ".join(MODES))

    # Sıkıştırma yazılmamışsa dosyalar olduğu gibi aktarılır
    compression = item.get("compression", "none")
    if compression not in COMPRESSIONS:
        return err("error.invalid_compression", value=repr(compression), valid=", ".join(COMPRESSIONS))

    # Yedek türü yazılmamışsa tam yedek (full) kabul edilir
    backup_type = item.get("backup_type", "full")
    if backup_type not in BACKUP_TYPES:
        return err("error.invalid_backup_type", value=repr(backup_type), valid=", ".join(BACKUP_TYPES))

    # Geri dönüşüm klasörü: boş (kapalı) ya da boş yer sınırı (GB, 1 ve üstü); sadece Taşı + yerel hedefte kullanılır
    recycle = item.get("recycle_free_gb")
    if recycle is not None and (not isinstance(recycle, int) or isinstance(recycle, bool) or recycle < 1):
        return err("error.invalid_recycle", value=repr(recycle))

    # Hedefe özel kontroller hedefin kendi dosyasında (targets/<tür>.py içindeki validate)
    error = target_module(target_type).validate(item, helpers())
    if error:
        return error

    retry = item.get("retry", {})
    if not isinstance(retry, dict):
        return err("error.retry_not_object")
    for field in ("count", "delay"):
        value = retry.get(field, DEFAULT_RETRY[field])
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return err("error.invalid_retry", field=field, value=repr(value))

    schedule = item.get("schedule")
    if not isinstance(schedule, dict):
        return err("error.schedule_missing")

    schedule_type = schedule.get("type")
    if schedule_type not in SCHEDULE_TYPES:
        return err("error.invalid_schedule_type", value=repr(schedule_type), valid=", ".join(SCHEDULE_TYPES))

    if schedule_type in ("daily", "weekly"):
        if not isinstance(schedule.get("time"), str) or not TIME_RE.match(schedule["time"]):
            return err("error.invalid_time", value=repr(schedule.get("time")))

    if schedule_type == "weekly":
        days = schedule.get("days")
        if not isinstance(days, list) or not days:
            return err("error.days_missing")
        bad_days = [day for day in days if day not in DAYS]
        if bad_days:
            return err("error.invalid_days", value=str(bad_days), valid=", ".join(DAYS))

    if schedule_type == "interval":
        minutes = schedule.get("minutes")
        if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
            return err("error.invalid_minutes", value=repr(minutes))

    return None


def apply_settings(raw):
    """config'teki "settings" bölümünü doğrular ve uygular. Hataları ({"code", "params"}) döndürür."""
    global history, min_free_bytes
    errors = []
    if not isinstance(raw, dict):
        errors.append(err("error.settings_not_object"))
        raw = {}

    new = dict(DEFAULT_SETTINGS)

    value = raw.get("log_dir", new["log_dir"])
    if isinstance(value, str) and value.strip():
        new["log_dir"] = value
    else:
        errors.append(err("error.invalid_log_dir", value=repr(value)))

    rules = {
        "log_retention_days": (0, "rule.non_negative"),   # 0 ya da pozitif tam sayı
        "history_max": (1, "rule.positive"),              # pozitif tam sayı
        "min_free_mb": (0, "rule.non_negative")
    }
    for name, (minimum, rule) in rules.items():
        value = raw.get(name, new[name])
        if isinstance(value, int) and not isinstance(value, bool) and value >= minimum:
            new[name] = value
        else:
            errors.append(err("error.invalid_setting", name=name, value=repr(value), rule=err(rule)))

    settings.update(new)
    min_free_bytes = settings["min_free_mb"] * 1024 * 1024
    if settings["history_max"] != history.maxlen:
        with running_lock:
            history = deque(history, maxlen=settings["history_max"])   # en yeni kayıtlar korunur
    try:
        apply_log_settings()
    except OSError as error:
        errors.append(err("error.log_dir_failed", error=error_info(error)))

    for error in errors:
        log.error("log.settings_error", error=error)
    return errors


def reload_config():
    """Config değiştiyse yeniden okur. Okunamazsa ya da bozuksa eski işlerle devam edilir."""
    global jobs, config_mtime, config_errors

    try:
        mtime = os.stat(CONFIG_PATH).st_mtime_ns
    except OSError as error:
        if config_mtime is None and isinstance(error, FileNotFoundError):
            return   # ilk açılış: dosya henüz yok, sunucudan işler gelince oluşur (hata değil)
        if config_mtime != "missing":
            log.error("log.config_missing", error=error_info(error))
            config_errors = [err("error.config_missing", error=error_info(error))]
            config_mtime = "missing"
        return

    if mtime == config_mtime:
        return
    config_mtime = mtime

    try:
        data = read_config()
    except (OSError, ValueError) as error:
        log.error("log.config_unreadable", error=error_info(error))
        config_errors = [err("error.config_unreadable", error=error_info(error))]
        return

    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        log.error("log.config_no_jobs")
        config_errors = [err("error.config_no_jobs")]
        return

    errors = apply_settings(data.get("settings", {}))

    valid_jobs = []
    keys = set()
    for number, item in enumerate(data["jobs"], start=1):
        error = validate_job(item)
        if error is None:
            key = (item["source"], item["target"])
            if key in keys:
                error = err("error.duplicate_job")
            keys.add(key)

        if error:
            log.error("log.job_skipped", number=number, error=error)
            errors.append(err("error.job_skipped", number=number, error=error))
            continue
        valid_jobs.append(item)

    jobs = valid_jobs
    config_errors = errors
    if state_loaded and claim_state(valid_jobs):
        save_state()
    log.info("log.config_loaded", valid=len(valid_jobs), skipped=len(data["jobs"]) - len(valid_jobs))


def claim_state(job_list):
    """Her işin kayıtları (son çalışma, yedeklenen dosyalar, katalog...) o işe ait olsun: aynı kaynak ve hedef
    klasörün kayıtları başka bir işe aitse (iş numarası ya da hedef türü farklı) sıfırlanır, yeni iş baştan başlar.
    Eski sürümden kalan, sahibi yazılmamış kayıtlar şimdiki işe verilir. Değişiklik olduysa True döner."""
    changed = False
    with running_lock:
        for job in job_list:
            key = (job["source"], job["target"])
            owner = [job.get("id"), job.get("target_type")]
            old = job_owners.get(key)
            if old == owner or key in running:
                continue   # aynı iş ya da şu an çalışıyor (bir sonraki okumada bakılır)
            if old is not None:
                for store in (last_runs, last_schedules, retries, catalog_sent, catalog_queue, backed_up,
                              last_errors, access_problems, last_results, unfinished):
                    store.pop(key, None)
                retention_checks.discard(key)
                log.info("log.state_reset", source=job["source"], target=job["target"])
            job_owners[key] = owner
            changed = True
    return changed


def get_retry(job):
    # Config'te yazılmayan değerler için varsayılanı kullan
    return {**DEFAULT_RETRY, **job.get("retry", {})}


def upload_chunk_size(size):
    """Buluta yüklerken bir istekte gönderilecek parça. 16 MB'a kadar dosya tek istekte gider; 1 GB'a kadar 16 MB'lık,
    daha büyükler 32 MB'lık parçalarla (daha az istek; kopan parçada en fazla 32 MB tekrar gönderilir).
    Küçük parçalar yavaş: her parça ayrı bir istek, bekleme süresi parça sayısıyla artar."""
    return 16 * 1024 * 1024 if size <= 1024 * 1024 * 1024 else 32 * 1024 * 1024


class HashingReader:
    """Dosyayı yüklenirken okur ve okunan baytlardan parmak izlerini (hash) hesaplar: dosya bir kez okunur.
    Yükleme kopan bir parçayı geri sarıp tekrar gönderirse aynı baytlar iki kez hesaplanmaz.
    progress(okunan bayt): ilerleme için; servis duruyorsa okuma durur (InterruptedError)."""

    def __init__(self, path, hashes, progress=None):
        self.file = open(lp(path), "rb")
        self.hashes = hashes
        self.progress = progress
        self.hashed = 0   # baştan bu bayta kadar hash'e eklendi

    def read(self, size=-1):
        if stopping.is_set():
            raise InterruptedError()   # servis duruyor
        start = self.file.tell()
        data = self.file.read(size)
        end = start + len(data)
        if start <= self.hashed < end:
            fresh = data[self.hashed - start:]
            for h in self.hashes:
                h.update(fresh)
            self.hashed = end
            if self.progress:
                self.progress(end)
        return data

    def finish(self):
        """Yükleme dosyanın sonuna kadar okumadıysa kalanı da hash'e ekler (normalde bir şey kalmaz)."""
        self.file.seek(self.hashed)
        while self.read(CHUNK_SIZE):
            pass

    def seek(self, offset, whence=0):
        return self.file.seek(offset, whence)

    def tell(self):
        return self.file.tell()

    def fileno(self):
        return self.file.fileno()   # boyutu öğrenmek için (yükleme kütüphaneleri)

    def close(self):
        self.file.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def calculate_hash(path, info=None):
    """Dosyanın SHA-256'sı. info verilirse okunan kısım ilerleme olarak yazılır (doğrulama da çubukta ilerler)."""
    sha256 = hashlib.sha256()
    total = os.path.getsize(lp(path)) if info is not None else 0
    done = 0
    with open(lp(path), "rb") as f:
        while True:
            if info is not None and stopping.is_set():
                raise InterruptedError()   # servis duruyor
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            sha256.update(chunk)
            done += len(chunk)
            if info is not None:
                info["copied"] = info["size"] * done // total if total else 0
    return sha256.hexdigest()


def needs_zip(job, path):
    """Dosya nasıl sıkıştırılacak: True (zip), "7z" ya da False (olduğu gibi). Kayıtlarda da bu değer tutulur (zip için
    True: eski kayıtlarla aynı). Zaten sıkıştırılmış dosyalar (fotoğraf, video, arşiv, Office belgesi: STORED_EXTENSIONS)
    tekrar sıkıştırılmaz, olduğu gibi aktarılır: küçülmezler, sadece zaman kaybettirirler. Şifreli işte her dosya şifreli
    7z olur (şifre 7z'nin içinde durur); zaten sıkıştırılmış olanlar 7z'nin içine sıkıştırılmadan konur."""
    if job.get("encrypt"):
        return "7z"
    if path.lower().endswith(STORED_EXTENSIONS):
        return False
    compression = job.get("compression", "none")
    if compression == "zip":
        return True
    if compression == "7z":
        return "7z"
    return False


def copy_suffix(zipped):
    """Hedefteki kopyanın eki: a.txt.zip, a.txt.7z ya da yok."""
    return ".7z" if zipped == "7z" else ".zip" if zipped else ""


def zip_one(path, zip_path, info):
    """Dosyayı tek başına zip_path'e zipler; kaynağın SHA-256'sını döndürür."""
    source_hash = hashlib.sha256()
    with open(lp(path), "rb") as src, open(lp(zip_path), "wb") as raw:
        with ZipFile(raw, "w", ZIP_DEFLATED) as zf:
            # force_zip64: 4 GB'tan büyük dosyalar da ziplenebilsin
            with zf.open(os.path.basename(path), "w", force_zip64=True) as dst:
                while True:
                    if stopping.is_set():
                        raise InterruptedError()   # servis duruyor
                    chunk = src.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    source_hash.update(chunk)
                    dst.write(chunk)
                    info["copied"] += len(chunk)   # ilerleme: kaynaktan okunan bayt
        # Bellekte bekleyen veriyi şimdi diske yazdır (elektrik kesintisine karşı)
        raw.flush()
        os.fsync(raw.fileno())
    return source_hash.hexdigest()


def zip_content_hash(zip_path, info=None):
    """Zip'in içindeki tek dosyayı açıp okur, SHA-256'sını döndürür (doğrulama için). info verilirse açılan kısım
    ilerleme olarak yazılır."""
    sha256 = hashlib.sha256()
    done = 0
    with ZipFile(lp(zip_path)) as zf, zf.open(zf.namelist()[0]) as f:
        while True:
            if info is not None and stopping.is_set():
                raise InterruptedError()
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            sha256.update(chunk)
            done += len(chunk)
            if info is not None:
                info["copied"] = done
    return sha256.hexdigest()


# 7z: her dosya tek başına bir .7z arşivine konur (LZMA2). Arşivi servis kendisi yazar (Python'un lzma modülü; ek
# kütüphane yok). Biçim her zaman aynı: 32 baytlık başlık, hemen ardından sıkıştırılmış veri, en sonda dosya bilgisi.
# API geri yüklerken bu düzene güvenip veriyi baştan sona açar (buluttan inerken beklemeden).
SEVENZIP_SIGNATURE = b"7z\xbc\xaf\x27\x1c\x00\x04"
SEVENZIP_DICT = 8 * 1024 * 1024   # sözlük boyutu sabit (8 MB): API açarken aynısını kullanır
SEVENZIP_FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 1, "dict_size": SEVENZIP_DICT}]
SEVENZIP_SLICE = 1024 * 1024   # sıkıştırıcıya bir seferde verilen miktar (ilerleme bu adımlarla görünür)
SEVENZIP_DICT_PROP = 22   # LZMA2'nin 8 MB için yazdığı ayar baytı: 2 << (22 // 2 + 11)


def sevenzip_number(n):
    """7z'nin sayı biçimi: ilk baytın baştaki 1 bitleri arkadan kaç bayt geleceğini söyler."""
    if n < 0x80:
        return bytes([n])
    for extra in range(1, 9):
        if extra == 8 or n < (1 << (7 * (extra + 1))):
            high = (n >> (8 * extra)) if extra < 8 else 0
            first = ((0xFF << (8 - extra)) & 0xFF) | high
            return bytes([first]) + (n & ((1 << (8 * extra)) - 1)).to_bytes(extra, "little")


def sevenzip_header(name, size, packed, crc, mtime_ns, inner=None, aes=None, compress=True):
    """Arşivin sonundaki dosya bilgisi (tek dosya). size 0 ise sıkıştırılmış veri yoktur (boş dosya).
    aes (salt, iv) verilirse şifreli: iki kodlayıcı, önce sıkıştırma (LZMA2; compress False ise Copy) sonra 7zAES;
    inner: sıkıştırılmış (şifrelenmeden önceki) boyut."""
    n = sevenzip_number
    h = b"\x01"   # Header
    if size:
        h += b"\x04"   # MainStreamsInfo
        h += b"\x06" + n(0) + n(1) + b"\x09" + n(packed) + b"\x00"   # PackInfo: veri 32. bayttan başlar, tek parça
        h += b"\x07\x0b" + n(1) + b"\x00"   # UnpackInfo, Folder: 1 tane, burada yazılı
        if aes is None:
            h += n(1) + b"\x21\x21" + n(1) + bytes([SEVENZIP_DICT_PROP])   # 1 kodlayıcı: LZMA2 (id 0x21) + sözlük ayarı
            h += b"\x0c" + n(size) + b"\x00"   # açılmış boyut
        else:
            salt, iv = aes
            props = bytes([SEVENZIP_AES_CYCLES | 0xC0, ((len(salt) - 1) << 4) | (len(iv) - 1)]) + salt + iv
            h += n(2) + ((b"\x21\x21" + n(1) + bytes([SEVENZIP_DICT_PROP])) if compress else b"\x01\x00")   # LZMA2 ya da Copy
            h += b"\x24" + SEVENZIP_AES_ID + n(len(props)) + props   # 7zAES (id 06F10701) + salt ve IV
            h += n(0) + n(1)   # bağ: 1. kodlayıcının girişi <- 2.'nin (AES) çıkışı
            h += b"\x0c" + n(size) + n(inner) + b"\x00"   # açılmış boyut, şifre çözülmüş (sıkıştırılmış) boyut
        h += b"\x08\x0a\x01" + struct.pack("<I", crc) + b"\x00"   # SubStreamsInfo: dosyanın CRC'si (7-Zip de böyle yazar)
        h += b"\x00"   # MainStreamsInfo sonu
    h += b"\x05" + n(1)   # FilesInfo: 1 dosya
    if not size:
        h += b"\x0e" + n(1) + b"\x80"   # EmptyStream: dosyanın verisi yok
        h += b"\x0f" + n(1) + b"\x80"   # EmptyFile: klasör değil, boş dosya
    names = b"\x00" + name.encode("utf-16-le") + b"\x00\x00"
    h += b"\x11" + n(len(names)) + names
    # Değişme zamanı (Windows FILETIME: 1601'den beri 100 ns)
    filetime = mtime_ns // 100 + 116444736000000000
    h += b"\x14" + n(10) + b"\x01\x00" + struct.pack("<Q", filetime)
    h += b"\x00\x00"   # FilesInfo sonu, Header sonu
    return h


def sevenzip_one(path, archive_path, info, mtime_ns, crypt=None, compress=True):
    """Dosyayı tek başına archive_path'e 7z olarak sıkıştırır; kaynağın SHA-256'sını döndürür.
    crypt (şifre, numara) verilirse AES-256 ile şifreler (compress False ise sıkıştırmadan, sadece şifreler)."""
    source_hash = hashlib.sha256()
    compressor = lzma.LZMACompressor(format=lzma.FORMAT_RAW, filters=SEVENZIP_FILTERS) if compress else None
    encryptor = aes = None
    if crypt:
        aes = (crypt[1], os.urandom(16))   # salt: şifrenin numarası; IV her dosyada rastgele
        encryptor = aes_cipher(sevenzip_key(crypt[0], aes[0]), aes[1]).encryptor()
    crc = size = packed = inner = 0
    with open(lp(path), "rb") as src, open(lp(archive_path), "wb") as dst:
        dst.write(b"\0" * 32)   # başlığın yeri: boyutlar belli olunca yazılır
        while True:
            if stopping.is_set():
                raise InterruptedError()   # servis duruyor
            chunk = src.read(CHUNK_SIZE)
            if not chunk:
                break
            source_hash.update(chunk)
            crc = zlib.crc32(chunk, crc)
            size += len(chunk)
            # 1 MB'lık dilimler: 7z yavaş sıkıştırdığında (özellikle zaten sıkışık veride) ilerleme ve hız düzenli
            # görünsün (8 MB'ı tek seferde vermek çubuğu saniyelerce durdurup sonra zıplatıyordu)
            for start in range(0, len(chunk), SEVENZIP_SLICE):
                if stopping.is_set():
                    raise InterruptedError()
                piece = chunk[start:start + SEVENZIP_SLICE]
                out = compressor.compress(piece) if compressor else piece
                inner += len(out)
                if encryptor:
                    out = encryptor.update(out)
                packed += len(out)
                dst.write(out)
                info["copied"] += len(piece)   # ilerleme: kaynaktan okunan bayt
        if size:
            out = compressor.flush() if compressor else b""
            inner += len(out)
            if encryptor:
                # AES 16 baytlık bloklarla çalışır: son blok sıfırla tamamlanır (gerçek boyut başlıkta: inner)
                out = encryptor.update(out + b"\0" * (-inner % 16)) + encryptor.finalize()
            packed += len(out)
            dst.write(out)
        else:
            packed = 0   # boş dosya: veri yazılmaz
            aes = None
        header = sevenzip_header(os.path.basename(path), size, packed, crc, mtime_ns, inner, aes, compress)
        dst.write(header)
        tail = struct.pack("<QQI", packed, len(header), zlib.crc32(header))
        dst.seek(0)
        dst.write(SEVENZIP_SIGNATURE + struct.pack("<I", zlib.crc32(tail)) + tail)
        # Bellekte bekleyen veriyi şimdi diske yazdır (elektrik kesintisine karşı)
        dst.flush()
        os.fsync(dst.fileno())
    return source_hash.hexdigest()


def sevenzip_inflate(decompressor, data):
    """Sıkıştırılmış parçayı açar; çıktı parça parça verilir (çok sıkışmış veri bellekte birden büyümesin)."""
    yield decompressor.decompress(data, max_length=CHUNK_SIZE)
    while not decompressor.eof and not decompressor.needs_input:
        yield decompressor.decompress(b"", max_length=CHUNK_SIZE)


def sevenzip_content_hash(archive_path, info=None, password=None):
    """7z'nin içindeki dosyayı açıp okur, SHA-256'sını döndürür (doğrulama için). Bozuksa None.
    Şifreliyse password ile çözülür (arşivdeki numara bu şifreninki olmalı)."""
    sha256 = hashlib.sha256()
    with open(lp(archive_path), "rb") as f:
        start = f.read(32)
        tail = start[12:32]
        if start[:8] != SEVENZIP_SIGNATURE or struct.unpack("<I", start[8:12])[0] != zlib.crc32(tail):
            return None
        packed, header_size, header_crc = struct.unpack("<QQI", tail)
        f.seek(32 + packed)
        header = f.read(header_size)
        if zlib.crc32(header) != header_crc:
            return None
        f.seek(32)
        layout = sevenzip_layout(header)
        coders = [coder_id for coder_id, _ in layout["coders"]]
        decryptor = None
        remaining = None   # şifreliyse: şifre çözülmüş verinin gerçek boyutu (sondaki dolgu atılır)
        if SEVENZIP_AES_ID in coders:
            if password is None:
                return None
            salt, iv = sevenzip_aes_props(layout["coders"][coders.index(SEVENZIP_AES_ID)][1])
            decryptor = aes_cipher(sevenzip_key(password, salt), iv).decryptor()
            remaining = layout["unpack"][1]
        decompressor = None
        if coders and coders[0] == b"\x21":
            decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_RAW,
                                                 filters=[{"id": lzma.FILTER_LZMA2, "dict_size": SEVENZIP_DICT}])
        left = packed
        while left:
            chunk = f.read(min(CHUNK_SIZE, left))
            if not chunk:
                return None
            left -= len(chunk)
            if decryptor:
                chunk = decryptor.update(chunk)
                chunk, remaining = chunk[:remaining], remaining - min(remaining, len(chunk))
            outs = sevenzip_inflate(decompressor, chunk) if decompressor else [chunk]
            for out in outs:
                sha256.update(out)
                if info is not None:
                    info["copied"] += len(out)   # ilerleme: açılan bayt
        if decompressor and packed and not decompressor.eof:
            return None
    return sha256.hexdigest()


# ---- Yedek şifreleme ----
# İşte "encrypt" açıksa her dosya şifreli bir 7z olur (AES-256, 7-Zip'in kendi biçimi: 7-Zip ile şifreyle açılabilir).
# Her yedeğin (tarih klasörünün) kendi rastgele şifresi vardır. Servis şifreyi sunucunun açık anahtarıyla (işle birlikte
# gelir, "backup_key") kilitler: kilitli şifre hem sunucuya gider hem de tarih klasörüne ".bykup-key-<numara>" dosyası
# olarak konur. Kilidi sadece sunucu açabilir. Servis şifreyi yedek bitene kadar tutar, sonra unutur: makine ele geçse
# bile eski yedekler açılamaz. Panelden geri yükleme aynen çalışır (sunucu açar).
# Arşivin "salt" alanında şifrenin numarası durur: sunucu, dosya başka tarih klasörüne taşınmış olsa da (son N yedek)
# hangi şifreyle açılacağını buradan bilir.
SEVENZIP_AES_ID = b"\x06\xf1\x07\x01"
SEVENZIP_AES_CYCLES = 19   # 7-Zip'in varsayılanı (anahtar türetme: 2^19 SHA-256)
KEY_FILE_PREFIX = ".bykup-key-"   # tarih klasöründeki kilitli şifre dosyası (sunucuya ulaşılamazsa ya da felakette)
# Zaten sıkıştırılmış dosyalar: tekrar sıkıştırılmaz (needs_zip); şifreli 7z'de sadece şifrelenir (çok daha hızlı, boyut aynı)
STORED_EXTENSIONS = (".7z", ".zip", ".rar", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".jpg", ".jpeg", ".png", ".gif",
                     ".webp", ".heic", ".mp3", ".mp4", ".m4a", ".m4v", ".mov", ".avi", ".mkv", ".webm", ".aac",
                     ".ogg", ".flac", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".jar", ".apk", ".cab", ".msi")
KEYS_PATH = os.path.join(os.path.dirname(STATE_PATH), "keys.json")   # süren yedeklerin şifreleri + gönderilecekler
run_keys = {}        # "<hedef türü>|<hedef>|<tarih klasörü>" -> {"id", "password", "sealed", "folder", ... "sent"}
keys_lock = threading.Lock()
derived_keys = {}    # (şifre, numara) -> AES anahtarı (türetme bir kez yapılır)


def sevenzip_key(password, salt):
    """7-Zip'in anahtar türetmesi: salt + şifre (UTF-16) + sayaç, 2^19 kez SHA-256'ya."""
    cache = (password, salt)
    if cache not in derived_keys:
        sha = hashlib.sha256()
        block = salt + password.encode("utf-16-le")
        for counter in range(1 << SEVENZIP_AES_CYCLES):
            sha.update(block + counter.to_bytes(8, "little"))
        derived_keys[cache] = sha.digest()
    return derived_keys[cache]


def aes_cipher(key, iv):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    return Cipher(algorithms.AES(key), modes.CBC(iv))


def load_run_keys():
    try:
        data = read_json(KEYS_PATH)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as error:
        log.error("log.keys_unreadable", error=error_info(error))
        return
    run_keys.update(data.get("run") or {})


def save_run_keys():
    try:
        write_json(KEYS_PATH, {"run": run_keys})
    except OSError as error:
        log.error("log.keys_unwritable", error=error_info(error))


def run_key(job, target, folder):
    """Bu yedeğin (tarih klasörünün) şifresi; yoksa oluşturulur: kilitlenir, tarih klasörüne kilitli hali konur,
    sunucuya gönderilir (ulaşılamazsa sonra)."""
    name = "%s|%s|%s" % (job.get("target_type", "local"), job["target"], folder)
    with keys_lock:
        entry = run_keys.get(name)
        if entry and entry.get("password"):
            return entry
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        pem = job.get("backup_key")
        if not isinstance(pem, str) or not pem.strip():
            raise ServiceError("error.encrypt_no_key")
        public = serialization.load_pem_public_key(pem.encode("ascii"))
        password = secrets.token_urlsafe(24)
        sealed = base64.b64encode(public.encrypt(password.encode("utf-8"), padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))).decode("ascii")
        entry = {"id": secrets.token_hex(8), "password": password, "sealed": sealed, "folder": folder,
                 "target": job["target"], "target_type": job.get("target_type", "local"), "sent": False}
        # Kilitli şifre tarih klasörüne de konur (sunucu kaydı kaybolursa ya da sunucuya hiç ulaşılamazsa)
        temp = os.path.join(tempfile.gettempdir(), "bksvc-key-" + secrets.token_hex(4) + TEMP_SUFFIX)
        try:
            with open(lp(temp), "w", encoding="utf-8") as f:
                json.dump({"v": 1, "id": entry["id"], "sealed": sealed}, f)
            key_rel = (KEY_FILE_PREFIX + folder + "-" + entry["id"]) if is_flat(job) else (folder + "/" + KEY_FILE_PREFIX + entry["id"])
            target.save(temp, key_rel,
                        {"copied": 0, "size": os.path.getsize(lp(temp)), "status": "copying"})
        finally:
            if os.path.exists(lp(temp)):
                os.remove(lp(temp))
        run_keys[name] = entry
        save_run_keys()
    send_run_keys()
    return entry


def forget_run_keys(job, folder):
    """Yedek bitti: şifre unutulur (makine ele geçse bile bu yedek açılamasın); sunucuya gitmediyse kilitli hali kalır."""
    prefix = "%s|%s|" % (job.get("target_type", "local"), job["target"])
    with keys_lock:
        changed = False
        for name in [n for n in run_keys if n.startswith(prefix) and run_keys[n].get("folder") == folder]:
            if run_keys[name].get("sent"):
                del run_keys[name]
            else:
                run_keys[name].pop("password", None)
            changed = True
        if changed:
            save_run_keys()


def send_run_keys():
    """Sunucuya gitmemiş kilitli şifreleri gönderir (5 saniyede bir de denenir)."""
    if machine is None:
        return
    with keys_lock:
        waiting = [(name, dict(entry)) for name, entry in run_keys.items() if not entry.get("sent")]
    for name, entry in waiting:
        body = {key: entry[key] for key in ("id", "sealed", "folder", "target", "target_type")}
        try:
            api_post("/machine/backup-keys", json.dumps(body, ensure_ascii=False).encode("utf-8"))
        except OSError:
            return   # sunucuya ulaşılamadı: sonra tekrar
        with keys_lock:
            current = run_keys.get(name)
            if current is not None and current.get("id") == entry["id"]:
                if current.get("password"):
                    current["sent"] = True
                else:
                    del run_keys[name]   # yedek bitmiş, şifre zaten unutulmuştu
                save_run_keys()


def sevenzip_layout(header):
    """Servisin yazdığı tek dosyalık 7z'nin başlığı: {"packed", "coders": [(id, ayar)], "unpack": [boyutlar]}."""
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
        return layout   # boş dosya: veri yok
    pos = 3   # 0x01 0x04 0x06
    _, pos = number(pos)
    _, pos = number(pos)
    layout["packed"], pos = number(pos + 1)   # 0x09
    pos += 3   # 0x00, 0x07 0x0b
    _, pos = number(pos)   # klasör sayısı (1)
    count, pos = number(pos + 1)   # dış veri yok (0x00), kodlayıcı sayısı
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
    pos += 1   # 0x0c
    for _ in range(count):
        size, pos = number(pos)
        layout["unpack"].append(size)
    return layout


def sevenzip_aes_props(props):
    """7zAES ayarı -> (salt, iv)."""
    first = props[0]
    if not first & 0xC0:
        return b"", b"\0" * 16
    second = props[1]
    salt_size = ((first >> 7) & 1) + (second >> 4)
    iv_size = ((first >> 6) & 1) + (second & 0x0F)
    salt = props[2:2 + salt_size]
    iv = props[2 + salt_size:2 + salt_size + iv_size]
    return salt, iv + b"\0" * (16 - len(iv))


def clear_readonly(path):
    """Windows'ta dosyanın salt okunur özelliğini kaldırır (dosya yoksa bir şey yapmaz)."""
    if os.name != "nt":
        return
    try:
        mode = os.stat(lp(path)).st_mode
    except FileNotFoundError:
        return
    if not mode & stat.S_IWRITE:
        os.chmod(lp(path), mode | stat.S_IWRITE)


# ---- Sistem klasörleri ----
# Servis root (Linux) / SYSTEM (Windows) olarak çalışır: makinedeki hemen her dosyayı okuyabilir ve silebilir. Panel
# hesabı ele geçirilse bile işletim sisteminin ve programların klasörleri yedeklenemesin, Taşı ile silinemesin, içlerine
# yedek yazılamasın diye bunlar ve bunları içine alan klasörler (C:\ ya da / gibi) kaynak ve yerel hedef olamaz.
_system_folders = None


def real_path(path):
    """Karşılaştırma için yolun gerçek hali: bağlantılar çözülmüş, Windows'ta küçük harf, sonunda ayraç yok."""
    path = os.path.normcase(os.path.realpath(unlp(path)))
    return path.rstrip("\\/") or path


def system_folders():
    global _system_folders
    if _system_folders is None:
        if os.name == "nt":
            names = [os.environ.get(name) for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432",
                                                       "ProgramData")]
            names += [r"C:\Windows", r"C:\Program Files", r"C:\Program Files (x86)", r"C:\ProgramData"]
        else:
            names = ["/etc", "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/boot", "/proc", "/sys",
                     "/dev", "/run", "/var/lib", "/var/run", "/var/spool", "/root", "/snap"]
        names += [BASE_DIR, globals().get("DATA_DIR"), globals().get("KEY_DIR"), globals().get("INSTALL_DIR")]
        _system_folders = sorted({real_path(name) for name in names if name})
    return _system_folders


def in_system_folder(path):
    """Yol bir sistem klasörü mü, içinde mi, ya da bir sistem klasörünü içine alıyor mu (C:\\, /, /var ...)?"""
    p = real_path(path)
    for folder in system_folders():
        if p == folder or p.startswith(folder + os.sep) or folder.startswith(p if p.endswith(os.sep) else p + os.sep):
            return True
    return False


def lock_folder(path):
    """Yedeğin tarih klasörüne ve recycle klasörüne sadece servis (root / SYSTEM) ve yöneticiler girebilsin: kaynakta
    sadece sahibinin okuyabildiği bir dosya, yedekte makinedeki herkesin okuyabileceği hale gelmesin. Geri yükleme
    panelden (servis) yapılır. Her klasöre bir kez bakılır; izin değiştirilemezse (FAT diski ...) yedek yine alınır.
    Windows'ta ağ klasörüne (\\\\sunucu\\paylasim) dokunulmaz: oradaki SYSTEM ve yöneticiler o sunucununkiler olduğu
    için servis kendi klasörüne giremez olurdu."""
    key = os.path.normcase(os.path.abspath(unlp(path)))
    if key in locked_folders:
        return
    locked_folders.add(key)
    try:
        if os.name != "nt":
            os.chmod(lp(path), 0o700)
        elif INSTALLED and not key.startswith("\\\\"):
            import ntsecuritycon
            import win32security
            dacl = win32security.ACL()
            for sid in (win32security.WinLocalSystemSid, win32security.WinBuiltinAdministratorsSid):
                dacl.AddAccessAllowedAceEx(win32security.ACL_REVISION,
                                           ntsecuritycon.OBJECT_INHERIT_ACE | ntsecuritycon.CONTAINER_INHERIT_ACE,
                                           ntsecuritycon.FILE_ALL_ACCESS, win32security.CreateWellKnownSid(sid))
            win32security.SetNamedSecurityInfo(
                unlp(path), win32security.SE_FILE_OBJECT,
                win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
                None, None, dacl, None)
    except Exception:
        pass


locked_folders = set()


def check_access(job):
    """İş için gereken izinler varsa None, yoksa sorunu ({"code", "params"}) döndürür."""
    if in_system_folder(job["source"]):
        return err("error.source_system")
    if job.get("target_type", "local") == "local" and in_system_folder(job["target"]):
        return err("error.target_system")
    # Kaynak: klasör var mı, listelenebiliyor mu, içindeki bir dosya okunabiliyor mu
    try:
        with os.scandir(lp(job["source"])) as entries:
            sample = next((e for e in entries if e.is_file() and not e.name.endswith(TEMP_SUFFIX)), None)
    except FileNotFoundError:
        return err("error.source_not_found")
    except NotADirectoryError:
        return err("error.source_not_folder")
    except OSError as error:
        return err("error.source_unlistable", error=error_info(error))

    if sample is not None:
        try:
            with open(sample.path, "rb") as f:
                f.read(1)
        except OSError as error:
            # Hata 32: dosya başka bir programda açık; bu bir izin sorunu değil
            if getattr(error, "winerror", None) != 32:
                return err("error.source_unreadable", name=sample.name, error=error_info(error))

    # Hedef hazır mı (klasör yazılabilir mi, token var mı ...): hedefin kendi dosyasında
    return get_target(job).check()


def disk_of(folder):
    """Klasörün bulunduğu diski ve boş alanı sorulacak yolu döndürür."""
    drive = os.path.splitdrive(os.path.abspath(folder))[0]
    if drive:
        return drive, drive + os.sep            # Windows: "C:" ya da "\\\\sunucu\\paylasim"
    return os.stat(folder).st_dev, folder       # Linux: diskin numarası


def reserve_space(folder, need):
    """Hedef diskte yeterli boş alan yoksa hata verir; varsa alanı bu dosya için ayırır."""
    disk, path = disk_of(folder)
    with space_lock:
        free = shutil.disk_usage(path).free - reserved.get(disk, 0)
        if free < need + min_free_bytes:
            # API bu hatayı koduyla tanır (D: hedef disk dolu)
            raise ServiceError("error.disk_full", need=need // 1048576, reserve=min_free_bytes // 1048576,
                               free=max(free, 0) // 1048576)
        reserved[disk] = reserved.get(disk, 0) + need
    return disk, need


def release_space(reservation):
    if reservation:
        with space_lock:
            reserved[reservation[0]] -= reservation[1]


# ---------------- Bulut hesaplarının erişimi ----------------
# Bulut hesaplarının token'ları makinede hiçbir dosyada durmaz: hedefi bulut olan iş çalışacağı zaman makinenin
# şirketinin o türden hesabının erişimi sunucudan istenir (/machine/cloud-token/<tür>) ve sadece hafızada tutulur.
# Geçici anahtar gelirse (expires_in) süresi dolmadan yenisi istenir; süresiz token da saatte bir yeniden istenir
# (sunucuda değiştirildiyse yenisi kullanılsın).
CLOUD_TOKENS = {}                  # tür -> (erişim, son geçerlilik zamanı); sadece hafızada
cloud_lock = threading.Lock()


def cloud_token(kind, fresh=False):
    """Bulut hesabının erişimi (içeriğini türün sunucu dosyası belirler, türün hedef dosyası kullanır).
    fresh: önbellektekini kullanma (geçici anahtarın süresi doldu, yenisi lazım)."""
    with cloud_lock:
        cached = CLOUD_TOKENS.get(kind)
        if cached and not fresh and cached[1] - time.time() > 300:
            return dict(cached[0], expires_in=int(cached[1] - time.time()))
    if machine is None:
        raise ServiceError("target.cloud_token_failed", error="no machine identity")
    request = urllib.request.Request(API_URL + "/machine/cloud-token/" + kind, headers=machine_headers())
    try:
        with urllib.request.urlopen(request, timeout=20, context=API_SSL) as response:
            token = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        # kind: mesajda türün kendi adı görünsün (dil dosyasındaki target.<tür>.label)
        label = {"code": "target.%s.label" % kind, "params": {}}
        if error.code == 404:
            raise ServiceError("target.cloud_account_missing", kind=label)   # şirketin bu türden hesabı yok
        if error.code == 409:
            raise ServiceError("target.cloud_token_invalid", kind=label)     # token çalışmıyor: yeniden eklenmeli
        raise ServiceError("target.cloud_token_failed", error="HTTP %d" % error.code)
    except (OSError, ValueError) as error:
        raise ServiceError("target.cloud_token_failed", error=str(error))
    lifetime = min(int(token.get("expires_in", 3600)), 3600)
    with cloud_lock:
        CLOUD_TOKENS[kind] = (token, time.time() + lifetime)
    return dict(token, expires_in=lifetime)


def available_target_types():
    """Hedef türleri: her tür targets/ klasöründe kendi klasöründe, aynı adlı dosyasıyla (targets/local/local.py ->
    "local" ...). Derlenmiş programda klasör yok: liste targets/__init__.py'de (build.bat derlemeden önce
    klasörlere bakıp yazar)."""
    if INSTALLED:
        import targets
        return sorted(targets.TYPES)
    folder = os.path.join(BASE_DIR, "targets")
    return sorted(name for name in os.listdir(folder)
                  if not name.startswith("_") and os.path.isfile(os.path.join(folder, name, name + ".py")))


def target_module(target_type):
    """Hedef türünün dosyasını yükler: "pcloud" -> targets/pcloud/pcloud.py"""
    return importlib.import_module("targets.%s.%s" % (target_type, target_type))


def remove_old_files(*folders):
    """Hedef türlerinin eski sürümlerden kalan dosyaları (örneğin makinede tutulan eski token'lar; artık sunucuda):
    her tür kendi dosyasında OLD_FILES ile söyler, burada silinir."""
    for target_type in available_target_types():
        try:
            names = getattr(target_module(target_type), "OLD_FILES", ())
        except ImportError:
            continue
        for folder in folders:
            for name in names:
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass


_helpers = None


def helpers():
    """Hedef dosyalarının kullandığı ortak yardımcılar (hedef dosyaları servisin geri kalanını bilmez)."""
    global _helpers
    if _helpers is None:
        _helpers = SimpleNamespace(
            upload_chunk_size=upload_chunk_size, HashingReader=HashingReader, FOLDER_PATTERN=FOLDER_PATTERN,
            BASE_DIR=BASE_DIR, DATA_DIR=DATA_DIR, CHUNK_SIZE=CHUNK_SIZE, TEMP_SUFFIX=TEMP_SUFFIX, stopping=stopping,
            lp=lp, norm_path=norm_path, lock_folder=lock_folder, calculate_hash=calculate_hash, clear_readonly=clear_readonly,
            reserve_space=reserve_space, release_space=release_space, list_files=list_files,
            ServiceError=ServiceError, err=err, error_info=error_info, cloud_token=cloud_token)
    return _helpers


def get_target(job):
    """İşin hedefi: config'teki target_type'a göre targets/ klasöründeki dosyadan."""
    return target_module(job["target_type"]).Target(job, helpers())


def backup_rel_path(job, path, folder, zipped):
    """Dosyanın hedefin içindeki yolu: "<tarih klasörü>/alt/a.txt" (sıkıştırılmışsa a.txt.zip / a.txt.7z).
    Tarihsiz işte (is_flat) en son yazılan sürümün yolu: "alt/a.txt" (tarih klasörü yok)."""
    rel = os.path.relpath(path, job["source"]).replace(os.sep, "/")
    return (rel if is_flat(job) else folder + "/" + rel) + copy_suffix(zipped)


# ---- Tarihsiz yedek (işte "dated": false) ----
# Yedekler tarih klasörüne değil doğrudan hedefe, kaynaktaki adıyla yazılır. Bir dosya değişince eski hali silinmez:
# önce adına, o halin yazıldığı yedeğin tarihi eklenir (uzantıdan önce: list~2026-12-27_02-00-00.bak), sonra yeni hali
# düz adla yazılır. Yani düz adlı dosya her zaman en güncel hal. Değişmeyen dosyaya dokunulmaz (Full da sadece yeni ve
# değişenleri yazar). Sistemin içinde (katalog, şifreler, geri yükleme, "son N") her sürüm yine "<tarih>/<yol>" diye
# bilinir: hedefteki gerçek ad sadece yazarken ve okurken çevrilir (sunucu geri yükleme ve "son N" için gerçek adları
# kendisi hesaplar).
VERSION_MARK = "~"
VERSION_RE = re.compile(r"~\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(\.|$)")   # adında sürüm tarihi olan dosya


def is_flat(job):
    return job.get("dated") is False


def versioned_rel(rel, folder):
    """Eski sürümün hedefteki adı: "alt/list.bak" + 2026-12-27_02-00-00 -> "alt/list~2026-12-27_02-00-00.bak"
    (rel sıkıştırma eki olmadan; ek sonra eklenir)."""
    head, _, name = rel.rpartition("/")
    base, ext = os.path.splitext(name)
    return (head + "/" if head else "") + base + VERSION_MARK + folder + ext


flat_lock = threading.Lock()   # tarihsiz işte ad kontrolü + ayırma
flat_reserved = {}             # (hedef, ad) -> şu an o adı yazan kaynak dosya


def name_taken(job, target, rel, path):
    """Hedefte bu ad başka bir dosyada mı: diskte (bulutta) var ya da başka bir dosya şu an o adı yazıyor"""
    other = flat_reserved.get((job["target"], rel))
    return (other is not None and other != path) or target.has(rel)


def own_plain(job, path, rel):
    """Hedefteki düz adlı dosya bu kaynak dosyanın önceki yedeği mi (kaydına göre)"""
    record = backed_up.get((job["source"], job["target"]), {}).get(path)
    return bool(record) and len(record) >= 4 and backup_rel_path(job, path, record[2], record[3]) == rel


def keep_old_version(job, target, path, folder):
    """Tarihsiz işte dosyanın yeni hali yazılmadan önce: hedefteki düz adlı eski hal, yazıldığı yedeğin tarihini adına
    alır (üstüne yazılıp kaybolmasın). Kaydı yoksa ya da eski hal bu yedekte yazıldıysa (tekrar deneme) dokunulmaz."""
    record = backed_up.get((job["source"], job["target"]), {}).get(path)
    if not record or len(record) < 4 or record[2] == folder:
        return
    rel = os.path.relpath(path, job["source"]).replace(os.sep, "/")
    suffix = copy_suffix(record[3])
    plain, old = rel + suffix, versioned_rel(rel, record[2]) + suffix
    if name_taken(job, target, old, path):
        # Sürümün adı hedefte başka bir dosyada (kaynakta adı tam bu olan bir dosya var): üstüne yazılmaz
        raise ServiceError("error.flat_name_conflict", path=path)
    if local_watcher:
        local_watcher.expect(job["target"], [plain])   # servisin kendi yeniden adlandırması: silinme sayılmaz
    target.move(plain, old, missing_ok=True)
    log.info("log.version_kept", path=path, version=target.display(old))


# ---- Geri dönüşüm klasörü (recycle) ----
# Taşı + yerel hedef işinde açılabilir (işte "recycle_free_gb": sayı). Taşınan dosya yedeği doğrulandıktan sonra
# kaynaktan silinmez, açık haliyle hedefteki "_bykup_recycle/<tarih klasörü>/..." altına taşınır. Hedefin diskinde boş
# yer sınırın (GB) altına düşünce recycle'daki en eski tarih klasöründen başlayarak dosyalar silinir; yedeklere
# (zip'ler, tarih klasörleri) hiç dokunulmaz. Kontrol her yedeğin başında ve sonunda yapılır.
RECYCLE_DIR = "_bykup_recycle"
FEATURES = ["recycle", "path_check", "encrypt", "local_watch", "flat"]   # servisin yapabildikleri (panel ve API, eski servisli makinede bunları kullanmaz)


def recycle_limit(job):
    """İşte recycle açıksa boş yer sınırı (bayt), değilse None."""
    gb = job.get("recycle_free_gb")
    if job.get("mode", "copy") != "move" or job.get("target_type", "local") != "local":
        return None
    if not isinstance(gb, int) or isinstance(gb, bool) or gb < 1:
        return None
    return gb * 1024 ** 3


def recycle_source(job, path, folder, info=None):
    """Taşınan dosyayı (yedeği doğrulandı) kaynaktan hedefteki recycle klasörüne taşır. Aynı diskte anında taşınır;
    farklı diskte önce geçici adla kopyalanır, diske yazdırılıp adı verilir, sonra kaynaktan silinir (yarıda kesilirse
    kaynak yerinde kalır, recycle'da yarım dosya gerçek adıyla görünmez). Recycle'daki yolu döndürür."""
    rel = folder + "/" + os.path.relpath(path, job["source"]).replace(os.sep, "/")
    dest = os.path.join(job["target"], RECYCLE_DIR, *rel.split("/"))
    os.makedirs(lp(os.path.dirname(dest)), exist_ok=True)
    lock_folder(os.path.join(job["target"], RECYCLE_DIR))
    if os.path.exists(lp(dest)):
        # Aynı adla daha önce taşınmış (örneğin kesintiden sonra): ikisi de kalsın
        base, ext = os.path.splitext(dest)
        n = 2
        while os.path.exists(lp("%s (%d)%s" % (base, n, ext))):
            n += 1
        dest = "%s (%d)%s" % (base, n, ext)
    clear_readonly(path)
    try:
        os.rename(lp(path), lp(dest))   # aynı disk: sadece yeri değişir
        if info is not None:
            info["copied"] = info["size"] or 0
        return dest
    except OSError:
        pass   # farklı disk (ya da ağ klasörü): kopyala + sil
    temp = dest + TEMP_SUFFIX
    try:
        with open(lp(path), "rb") as src, open(lp(temp), "wb") as dst:
            while True:
                if stopping.is_set():
                    raise InterruptedError()
                chunk = src.read(CHUNK_SIZE)
                if not chunk:
                    break
                dst.write(chunk)
                if info is not None:
                    info["copied"] = min(info["size"] or 0, info["copied"] + len(chunk))
            dst.flush()
            os.fsync(dst.fileno())
        shutil.copystat(lp(path), lp(temp))
        if os.path.getsize(lp(temp)) != os.path.getsize(lp(path)):
            raise OSError("recycle copy size mismatch")
        os.replace(lp(temp), lp(dest))
    except BaseException:
        try:
            os.remove(lp(temp))
        except OSError:
            pass
        raise
    os.remove(lp(path))
    return dest


def recycle_clean_temp(job, folder):
    """Ani kesintide (elektrik, çökme) recycle'a kopyalanırken yarım kalan geçici dosyaları siler: sadece bu çalışmanın
    recycle klasöründe. Kaynaktaki dosya yerinde durduğu için bir şey kaybolmaz; devam edilince yeniden taşınır."""
    if recycle_limit(job) is None or not folder:
        return
    for current, _, names in os.walk(lp(os.path.join(job["target"], RECYCLE_DIR, folder))):
        for name in names:
            if name.endswith(TEMP_SUFFIX):
                try:
                    os.remove(os.path.join(current, name))
                except OSError:
                    pass


recycle_lock = threading.Lock()   # aynı anda iki temizlik çalışmasın (yedeğin başı ve sonu, birden çok iş)
# İş -> son kontrolde boş yer sınıra yetişmedi mi: {"free": "580.3", "limit": 581} ya da None (yetişti). Durumla API'ye
# gider: API sorun açar (bildirim) ya da kapatır. Servis açıldığından beri kontrol yapılmamış iş listede yoktur.
recycle_low = {}


def recycle_free_space(job):
    """Hedefin diskinde boş yer sınırın altındaysa recycle'daki en eski dosyaları siler (en eski tarih klasöründen
    başlayarak, sınır aşılana kadar). Silinecek bir şey kalmadıysa uyarı yazılır (yedekler silinmez)."""
    limit = recycle_limit(job)
    if limit is None:
        return
    root = os.path.join(job["target"], RECYCLE_DIR)
    with recycle_lock:
        try:
            free = shutil.disk_usage(lp(job["target"])).free
        except OSError as error:
            log.error("log.recycle_check_failed", target=job["target"], error=error_info(error))
            return
        key = (job["source"], job["target"])
        if free >= limit:
            recycle_low[key] = None
            return
        removed = freed = 0
        try:
            folders = sorted(name for name in os.listdir(lp(root)) if os.path.isdir(lp(os.path.join(root, name))))
        except OSError:
            folders = []   # recycle henüz yok
        for name in folders:
            top = os.path.join(root, name)
            files = []
            for current, _, names in os.walk(lp(top)):
                files += [os.path.join(current, n) for n in names]
            files.sort(key=lambda f: (os.path.getmtime(f) if os.path.exists(f) else 0, f))   # klasör içinde de eskiden
            for file in files:
                try:
                    size = os.path.getsize(file)
                    clear_readonly(file)
                    os.remove(file)
                except OSError as error:
                    log.error("log.recycle_delete_failed", path=unlp(file), error=error_info(error))
                    continue
                removed += 1
                freed += size
                free = shutil.disk_usage(lp(job["target"])).free
                if free >= limit:
                    break
            # Boşalan klasörleri kaldır (içten dışa)
            for current, _, _ in sorted(os.walk(lp(top)), key=lambda w: len(w[0]), reverse=True):
                try:
                    os.rmdir(current)
                except OSError:
                    pass
            if free >= limit:
                break
        gb = limit // 1024 ** 3
        if removed:
            log.info("log.recycle_cleaned", count=removed, size=round(freed / 1024 ** 2), limit=gb, target=job["target"])
        if free < limit:
            log.warning("log.recycle_still_low", free="%.1f" % (free / 1024 ** 3), limit=gb, target=job["target"])
            recycle_low[key] = {"free": "%.1f" % (free / 1024 ** 3), "limit": gb}
        else:
            recycle_low[key] = None


def already_backed_up(job, key, path):
    """Incremental: bu dosyanın tam bu hali (aynı boyut, aynı değişme zamanı) daha önce yedeklendi mi?
    Yedeklendiyse kaydını [boyut, zaman, klasör, zip'li mi, kaynak SHA-256, hedefteki hash], yedeklenmediyse None döndürür."""
    record = backed_up.get(key, {}).get(path)
    if not record or len(record) < 6 or not record[4] or not record[5]:
        return None   # kayıt yok (ya da bu sürümden önceki eski biçimde)
    try:
        source_info = os.stat(lp(path))
    except OSError:
        return None   # dosya bu arada silinmiş: kopyalamaya çalışılınca hata olarak görünür
    if record[:2] != [source_info.st_size, source_info.st_mtime_ns]:
        return None   # dosya o yedekten sonra değişmiş
    # Hedefte o kopya hâlâ duruyor mu? (elle silindiyse tekrar yedeklenir)
    if not get_target(job).exists(backup_rel_path(job, path, record[2], record[3])):
        return None
    return record


def verify_backup(job, target, path, record):
    """Taşı + incremental: kaynağı kopyalamadan silmeden önce iki kontrol:
    1) hedefteki kopya bizim koyduğumuz dosya mı (hash'i kayıttakiyle aynı mı)
    2) kaynak, o zaman yedeklenen içerikle birebir aynı mı"""
    folder, zipped, source_sha256, stored_hash = record[2:6]
    if not target.verify(backup_rel_path(job, path, folder, zipped), stored_hash):
        return False
    return calculate_hash(path) == source_sha256


def save_file(job, target, path, folder, info, source_info):
    """Bir dosyayı (gerekirse zip'leyerek) hedefe koyar; bütün hedef türleri için aynı akış.
    Kayıt için (zip'li mi, kaynağın SHA-256'sı, hedefteki dosyanın hash'i) döndürür."""
    zipped = needs_zip(job, path)
    rel = backup_rel_path(job, path, folder, zipped)
    info["target"] = target.display(rel)

    upload_path = path
    temp_zip = None
    reserved = None   # tarihsiz işte yazılmakta olan ad
    try:
        if zipped:
            # Önce bu bilgisayarın geçici klasöründe zip'le ve zip'i doğrula; hedefe zip konur
            temp_zip = os.path.join(tempfile.gettempdir(), "bksvc-" + secrets.token_hex(4) + copy_suffix(zipped) + TEMP_SUFFIX)
            info["status"] = "zipping"
            info["compression"] = "7z" if zipped == "7z" else "zip"   # panel: "Compressing (7z)"
            if zipped == "7z":
                crypt = None
                compress = True
                if job.get("encrypt"):
                    entry = run_key(job, target, folder)
                    crypt = (entry["password"], bytes.fromhex(entry["id"]))
                    # Şifreli işte zaten sıkıştırılmış dosya sadece şifrelenir (eski "None + şifreli" işte de her şey)
                    compress = (job.get("compression", "none") != "none"
                                and not path.lower().endswith(STORED_EXTENSIONS))
                    info["compression"] = "7z_encrypt" if compress else "encrypt"   # panel: "Encrypting"
                source_sha256 = sevenzip_one(path, temp_zip, info, source_info.st_mtime_ns, crypt, compress)
                info["status"], info["copied"] = "checking_archive", 0   # panel: sıkıştırılmış dosya kontrol ediliyor
                if source_sha256 != sevenzip_content_hash(temp_zip, info, crypt[0] if crypt else None):
                    raise ServiceError("error.7z_verify_failed", path=path)
            else:
                source_sha256 = zip_one(path, temp_zip, info)
                info["status"], info["copied"] = "checking_archive", 0
                if source_sha256 != zip_content_hash(temp_zip, info):
                    raise ServiceError("error.zip_verify_failed", path=path)
            os.utime(lp(temp_zip), ns=(source_info.st_atime_ns, source_info.st_mtime_ns))   # zip'in tarihi = kaynağın tarihi
            upload_path = temp_zip

        info["copied"] = 0
        if is_flat(job):
            # Dosyalar aynı anda yedekleniyor: adların kontrolü ve ayrılması tek kilitte (biri eski sürümünü bir ada
            # taşırken öteki aynı adı yazmasın). Yazılmakta olan ad yazma bitene kadar ayrılmış sayılır.
            with flat_lock:
                keep_old_version(job, target, path, folder)
                if VERSION_RE.search(os.path.basename(path)) and not own_plain(job, path, rel) and name_taken(job, target, rel, path):
                    # Adı eski sürüm adına benziyor (list~2026-12-27_02-00-00.bak) ve hedefte bu adda başka bir dosyanın
                    # sürümü duruyor (kaynakta list.bak da var, tarih bir yedeğimizin saatiyle saniyesine kadar aynı):
                    # üstüne yazılmaz, hiçbir sürüm kaybolmasın
                    raise ServiceError("error.flat_name_conflict", path=path)
                flat_reserved[(job["target"], rel)] = path
            reserved = (job["target"], rel)
        file_sha256, stored_hash = target.save(upload_path, rel, info)
        if not zipped:
            source_sha256 = file_sha256
    finally:
        # Geçici zip'i her durumda sil
        if temp_zip and os.path.exists(lp(temp_zip)):
            os.remove(lp(temp_zip))
        if reserved is not None:
            with flat_lock:
                flat_reserved.pop(reserved, None)

    # Kaynak yedekleme sırasında değiştiyse kopya karışık olabilir: hata say, yeniden deneme kuralı tekrar dener
    after = os.stat(lp(path))
    if (after.st_size, after.st_mtime_ns) != (source_info.st_size, source_info.st_mtime_ns):
        raise ServiceError("error.file_changed", path=path)

    log.info("log.7z_saved" if zipped == "7z" else "log.zipped" if zipped else "log.saved", path=path, target=info["target"])
    return zipped, source_sha256, stored_hash


LINK_TAGS = (0xA0000003, 0xA000000C)   # Windows: junction (bağlantı noktası) ve symlink


def entry_is_link(entry):
    """Klasör girdisi bir bağlantı mı (Linux symlink; Windows symlink ya da junction)?"""
    if entry.is_symlink():
        return True
    if os.name == "nt":
        try:
            return getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0) in LINK_TAGS
        except OSError:
            return False
    return False


def list_files(source):
    """Kaynaktaki dosyalar, alt klasörler dahil (os.walk sırasıyla). Bağlantılar (symlink, junction) kaynağın dışını
    gösterebilir; servis root / SYSTEM olduğu için yoksa makinedeki herhangi bir dosya (ya da klasör) bir bağlantıyla
    yedeğe sokulabilir, Taşı ile silinebilirdi. O yüzden bağlantı klasörlerine girilmez; bağlantı dosya kaynağın
    dışını gösteriyorsa yedeklenmez."""
    paths, root, folders = [], None, [lp(source)]
    while folders:
        folder = folders.pop()
        try:
            with os.scandir(folder) as iterator:
                entries = list(iterator)
        except OSError:
            continue   # açılamayan klasör atlanır (os.walk gibi)
        subfolders = []
        for entry in entries:
            link = entry_is_link(entry)
            try:
                is_dir = entry.is_dir()
            except OSError:
                is_dir = False
            if is_dir:
                if not link:
                    subfolders.append(entry.path)
                continue
            if entry.name.endswith(TEMP_SUFFIX):
                continue   # yarım kalmış geçici dosya: yedekleme
            if link:
                if root is None:
                    root = real_path(source)
                target = real_path(entry.path)
                if target != root and not target.startswith(root + os.sep):
                    continue
            # Önekli yolu loglarda ve hesaplarda normal haliyle kullan
            paths.append(unlp(entry.path))
        folders.extend(reversed(subfolders))
    return paths


def is_due(job, key, now):
    schedule = job["schedule"]
    last_run = last_runs.get(key)

    # Zamanlama, iş son çalıştığından beri değiştiyse iş yeni bir iş gibi sayılır
    if key in last_schedules and last_schedules[key] != schedule:
        last_run = None

    if schedule["type"] == "interval":
        if last_run is None:
            return True
        return now - last_run >= timedelta(minutes=schedule["minutes"])

    if schedule["type"] in ("daily", "weekly"):
        if schedule["type"] == "weekly" and DAYS[now.weekday()] not in schedule["days"]:
            return False
        if now.strftime("%H:%M") < schedule["time"]:
            return False
        return last_run is None or last_run.date() != now.date()

    return False


def record_catalog(job, key, folder, paths, full, incomplete=None):
    """Yedek bitti: kaynağın şimdiki halini katalogdaki son haliyle karşılaştırır, farkı gönderilmek üzere sıraya koyar.
    paths: bakılacak dosyalar. full: paths kaynaktaki bütün dosyalar mı (öyleyse listede olmayanlar silinmiştir).
    Her dosya için son başarılı kopyası kaydedilir (backed_up): hiç yedeklenememiş dosya katalogda yer almaz.
    Taşı işlerinde dosyayı servis kendisi siliyor: silinmiş sayılmaz (katalog o güne kadar taşınan her şeyi gösterir).
    incomplete: yarım bırakılan çalışma {"done", "total", "started"} (Geri yükle'de "Incomplete"; sunucu bildirir)."""
    with running_lock:
        records = backed_up.get(key, {})
        previous = catalog_sent.get(key, {})
        current = {}
        for path in paths:
            record = records.get(path)
            if record and len(record) >= 4:
                rel = os.path.relpath(path, job["source"]).replace(os.sep, "/")
                current[rel] = [record[2], record[3] if record[3] == "7z" else bool(record[3]), record[0],
                                datetime.fromtimestamp(record[1] / 1e9).isoformat(timespec="seconds")]
        changed = {rel: value for rel, value in current.items() if previous.get(rel) != value}
        deleted = []
        if full and job.get("mode", "copy") != "move":
            deleted = [rel for rel in previous if rel not in current]
        if not changed and not deleted and not incomplete:
            # Yeni yedek yok, katalog gönderilmeyecek: saklama sayısı düşürüldüyse yine uygulansın diye sunucuya sorulur
            retention_checks.add(key)
            return
        gone = set(deleted)
        catalog_sent[key] = {rel: value for rel, value in previous.items() if rel not in gone}
        catalog_sent[key].update(changed)
        # Parçalar sırayla gider; sunucu aynı tarih klasörünün parçalarını tek yedekte birleştirir
        items = list(changed.items())
        parts = max(1, -(-len(items) // CATALOG_CHUNK), -(-len(deleted) // CATALOG_CHUNK))
        for i in range(parts):
            part = slice(i * CATALOG_CHUNK, (i + 1) * CATALOG_CHUNK)
            catalog_queue.setdefault(key, []).append({"job_id": job.get("id"), "source": job["source"],
                                                      "target": job["target"], "folder": folder,
                                                      "changed": dict(items[part]), "deleted": deleted[part],
                                                      **({"incomplete": incomplete} if incomplete else {})})


def send_catalog():
    """Sıradaki katalog kayıtlarını sunucuya sırayla gönderir. İnternet yoksa sonra tekrar denenir (sıra state.json'da
    kalır). Sunucu kaydı reddederse (bozuk) atılır, sıra tıkanmasın."""
    sent = False
    with running_lock:
        queues = [(key, list(queue)) for key, queue in catalog_queue.items() if queue]
    for key, queue in queues:
        for item in queue:
            try:
                status, answer = api_call("/machine/catalog", item, timeout=60)
            except (OSError, ValueError):
                return   # internet yok: sonra
            if status >= 500:
                return
            if status >= 400:
                log.error("log.catalog_rejected", status=status)
            elif answer.get("retention"):
                start_retention(answer["retention"])   # "son N yedek" aşıldı: en eski yedeği sil
            with running_lock:
                queue_now = catalog_queue.get(key)
                if queue_now and queue_now[0] is item:
                    queue_now.pop(0)
                    if not queue_now:
                        del catalog_queue[key]
            sent = True
    if sent:
        save_state()

    # Değişiklik olmayan yedekler: "son N yedek" sayısı aşıldı mı (ayar düşürüldüyse)
    with running_lock:
        checks = list(retention_checks)
        retention_checks.clear()
    for key in checks:
        job = next((j for j in jobs if (j["source"], j["target"]) == key and j.get("id") is not None), None)
        if job is None:
            continue
        try:
            status, answer = api_call("/machine/retention/check", {"job_id": job["id"], "source": job["source"],
                                                                   "target": job["target"]})
        except (OSError, ValueError):
            with running_lock:
                retention_checks.update(checks)   # internet yok: sonra tekrar
            return
        if status == 200 and answer.get("retention"):
            start_retention(answer["retention"])


retention_lock = threading.Lock()   # aynı anda tek silme işi


def start_retention(plan):
    """Sunucunun "son N yedek" planını ayrı thread'de uygular (taşıma bulutta sürebilir; durum raporları beklemesin).
    Başka bir silme sürüyorsa bu plan atlanır: sunucu bir sonraki yedekten sonra tekrar önerir."""
    def worker():
        if not retention_lock.acquire(blocking=False):
            return
        try:
            apply_retention(plan)
        finally:
            retention_lock.release()
    threading.Thread(target=worker, daemon=True).start()


def apply_retention(plan):
    """"Son N yedek": sunucunun planına göre en eski yedeğin klasöründeki gerekli dosyaları bir sonraki yedeğin
    klasörüne taşır, sonra en eski klasörü siler ve sunucuya bildirir (katalogda iki yedek birleşir). Bir adım
    yarıda kalırsa klasör silinmez; sunucu bir sonraki yedekten sonra planı tekrar verir (taşınmış dosyalar atlanır).
    Hâlâ fazla yedek varsa sunucu sıradaki planı döndürür."""
    while plan:
        job = next((j for j in jobs if j.get("id") == plan.get("job_id")), None)
        if job is None:
            return
        key = (job["source"], job["target"])
        oldest, following, moves = plan.get("oldest", ""), plan.get("next", ""), plan.get("move") or []
        flat = plan.get("flat") is True
        renames, removes = (plan.get("rename") or [], plan.get("delete") or []) if flat else ([], [])
        # Sadece servisin kendi tarih klasörleri, ve sadece o iki klasör arasında taşıma. Tarihsiz işte gerçek adlar
        # (sürüm adı değiştirme, eski sürüm silme): hedefin içinde kalan yollar
        if (not FOLDER_PATTERN.match(oldest) or not FOLDER_PATTERN.match(following)
                or any(not src.startswith(oldest + "/") or not dst.startswith(following + "/") or ".." in src.split("/")
                       or ".." in dst.split("/") for src, dst in moves)
                or not all(inside_rel(p) for pair in renames for p in pair) or not all(inside_rel(p) for p in removes)
                or not all(isinstance(pair, list) and len(pair) == 2 for pair in renames)):
            log.error("log.retention_bad_plan", source=job["source"], target=job["target"])
            return
        with running_lock:
            if key in running:
                return   # iş çalışıyor: bir sonraki yedekten sonra
        try:
            target = get_target(job)
            if flat:
                if local_watcher:   # servisin kendi silmesi ve yeniden adlandırması: silinme sayılmaz
                    local_watcher.expect(job["target"], [oldest] + removes + [src for src, _ in renames])
                for src, dst in renames:
                    target.move(src, dst, missing_ok=True)
                for rel in removes:
                    target.remove_file(rel)
            else:
                for src, dst in moves:
                    target.move(src, dst)
                if local_watcher:
                    local_watcher.expect(job["target"], [oldest])   # servisin kendi silmesi: silinme sayılmaz
                target.remove_folder(oldest)
        except Exception:
            log.exception("log.retention_failed", folder=oldest, source=job["source"], target=job["target"])
            return
        log.info("log.retention_removed", folder=oldest, moved=len(moves), source=job["source"], target=job["target"])

        # Makinedeki kayıtlar: taşınan dosyaların kopyası artık sonraki klasörde; silinen klasördeki diğer kopyalar yok
        moved = {src for src, _ in moves}
        with running_lock:
            files = backed_up.get(key, {})
            for path, record in list(files.items()):
                if len(record) >= 4 and record[2] == oldest:
                    rel = os.path.relpath(path, job["source"]).replace(os.sep, "/")
                    if oldest + "/" + rel + copy_suffix(record[3]) in moved:
                        record[2] = following
                    else:
                        del files[path]
            entries = catalog_sent.get(key, {})
            for rel, value in list(entries.items()):
                if value[0] == oldest:
                    if oldest + "/" + rel + copy_suffix(value[1]) in moved:
                        value[0] = following
                    else:
                        del entries[rel]
        save_state()

        try:
            status, answer = api_call("/machine/retention/done", {"job_id": job.get("id"), "source": job["source"],
                                                                  "target": job["target"], "oldest": oldest,
                                                                  "next": following}, timeout=60)
        except (OSError, ValueError):
            return   # sunucu sonra tekrar plan verir; klasör zaten silindi, taşımalar atlanır
        plan = answer.get("retention") if status == 200 else None


def clean_temp(job, folder):
    """Ani kesintide (elektrik, çökme) hedefte yarım kalan geçici dosyaları (.bksvc.part) siler: sadece bu çalışmanın
    tarih klasöründe ve sadece servisin kendi geçici dosyaları. Bulut hedeflerinde yarım yükleme dosya bırakmaz."""
    try:
        target = get_target(job)
        if not folder or not hasattr(target, "clean_temp"):
            return
        removed = target.clean_temp("" if is_flat(job) else folder)   # tarihsiz işte geçici dosyalar hedefin kökünde
    except Exception as error:
        log.error("log.temp_clean_failed", folder=folder, error=error_info(error))
        return
    if removed:
        log.info("log.temp_cleaned", count=removed, folder=folder)


def done_in_run(key, folder):
    """Kayıtlara göre bu çalışmanın tarih klasörüne yedeklenmiş dosyalar (running_lock tutulurken çağrılır)."""
    return [path for path, record in backed_up.get(key, {}).items() if len(record) >= 3 and record[2] == folder]


def give_up_unfinished(job, key, unf):
    """Yarım kalan çalışmaya devam edilmiyor, yerine yeni yedek başlıyor (kesintinin üzerinden çok zaman geçti ya da
    bir sonraki yedeğin zamanı geldi). Kopyaladığı dosyalar Geri yükle'de "Incomplete" bir yedek olarak görünür;
    sunucu yarım kaldığını bildirir."""
    folder = unf["folder"]
    clean_temp(job, folder)
    recycle_clean_temp(job, folder)
    with running_lock:
        done = done_in_run(key, folder)
    total = unf.get("total") or len(done)
    log.warning("log.backup_incomplete", folder=folder, done=len(done), total=total,
                source=job["source"], target=job["target"])
    record_catalog(job, key, folder, done, False,
                   incomplete={"done": len(done), "total": total, "started": unf.get("started")})


def start_job(pool, job, key, paths, retries_left, folder, verify=None, listed=None, already=0):
    """folder: bu çalışmanın tarih klasörü. verify: Taşı + incremental'da önce doğrulanacak dosyalar {dosya: kaydı}.
    listed: normal çalışmada kaynaktaki bütün dosyalar (katalog için; yeniden denemede None).
    already: yarım kalan çalışmaya devam ediliyorsa kesintiden önce yedeklenmiş dosya sayısı (sonuçta toplam görünsün)."""
    verify = verify or {}
    with running_lock:
        running[key] = {"pending": len(paths), "total": len(paths), "failed_paths": [], "retries_left": retries_left,
                        "folder": folder, "paths": list(paths), "listed": listed, "already": already}

    # Her dosya ayrı bir görev: boştaki thread hangisiyse o alır
    for path in paths:
        pool.submit(run_file, path, job, key, folder, verify.get(path))


def run_file(path, job, key, folder, verify_record=None):
    global history_dirty
    akey = (key, path)
    info = {
        "source": path, "target": None, "size": None, "copied": 0,
        "status": "queued", "start": now_text(), "end": None, "error": None,
        "job_source": job["source"], "job_target": job["target"]   # panel dosyayı işiyle eşleştirsin
    }
    with running_lock:
        active[akey] = info

    failed = False
    cancelled = False
    try:
        source_info = os.stat(lp(path))   # incremental kaydı için: kopyalamadan önceki boyut ve değişme zamanı
        info["size"] = source_info.st_size
        target = get_target(job)
        if verify_record and verify_backup(job, target, path, verify_record):
            # Taşı + incremental: önceki bir yedekte birebir aynısı var, kopyalamaya gerek yok; aşağıda kaynaktan silinir
            saved_folder, zipped, source_sha256, stored_hash = verify_record[2:6]
            info["copied"] = source_info.st_size
            info["target"] = target.display(backup_rel_path(job, path, saved_folder, zipped))
            log.info("log.already_backed_up", folder=saved_folder, path=path)
        else:
            saved_folder = folder
            zipped, source_sha256, stored_hash = save_file(job, target, path, folder, info, source_info)

        # Dosyayı "yedeklendi" diye kaydet (boyut + değişme zamanı + tarih klasörü). Incremental bu kayda bakar;
        # taşınan dosya kaynağa geri konursa da tanınır
        record = [source_info.st_size, source_info.st_mtime_ns, saved_folder, zipped, source_sha256, stored_hash]
        with running_lock:
            backed_up.setdefault(key, {})[path] = record
        moving = job.get("mode", "copy") == "move"
        journal_record(key, path, record, moving)   # ani kesintide de bilinsin (Taşı'da kaynaktan silmeden önce diske)

        # Taşıma: dosya hedefte doğrulandı, şimdi kaynaktan sil (geri dönüşüm açıksa açık haliyle recycle'a taşı)
        if moving and recycle_limit(job) is not None:
            info["status"], info["copied"] = "recycling", 0   # panel: asıl dosya geri dönüşüm klasörüne taşınıyor
            log.info("log.source_recycled", path=path, recycle=recycle_source(job, path, folder, info))
        elif moving:
            info["status"] = "deleting"   # panel: asıl dosya kaynaktan siliniyor
            clear_readonly(path)   # salt okunur dosya Windows'ta silinemez
            os.remove(lp(path))
            log.info("log.source_deleted", path=path)
        info["status"] = "done"
    except InterruptedError:
        cancelled = True
        info["status"] = "cancelled"
        info["error"] = err("error.service_stopping")
        log.info("log.copy_cancelled", path=path)
    except Exception as error:
        failed = True
        info["status"] = "error"
        info["error"] = error_info(error)
        log.exception("log.copy_failed", path=path)
    finally:
        info["end"] = now_text()
        with running_lock:
            del active[akey]
            history.append(info)
            history_dirty = True
            if failed:
                last_errors[key] = info["error"]

        retry = None
        with running_lock:
            state = running[key]
            state["pending"] -= 1
            if failed:
                state["failed_paths"].append(path)
            if cancelled:
                state["cancelled"] = True
            done = state["pending"] == 0

            if done and state.get("cancelled"):
                # Servis durdu: sonuç yazılmaz, çalışma "yarım" kalır; servis açılınca kaldığı yerden devam eder
                del running[key]
                done = False

            if done:
                del running[key]
                unfinished.pop(key, None)   # çalışma bitti (hatalı dosyalar varsa yeniden deneme ayrıca kayıtlı)
                # Panelde gösterilecek sonuç: ne zaman bitti, kaç dosyadan kaçı hatalı
                last_results[key] = {
                    "finished": now_text(),
                    "files": state["total"] + state.get("already", 0),
                    "failed": len(state["failed_paths"])
                }
                if not state["failed_paths"]:
                    last_errors.pop(key, None)   # iş tamamen başarılı: eski hatayı temizle
                # Hatalı dosya varsa ve hak kaldıysa sadece onları yeniden denemek üzere sıraya koy
                if state["failed_paths"] and state["retries_left"] > 0:
                    retry = {
                        "paths": state["failed_paths"],
                        "at": time.time() + get_retry(job)["delay"],
                        "left": state["retries_left"] - 1,
                        "folder": state["folder"]   # hatalı dosyalar aynı tarih klasörüne tekrar denenir
                    }
                    retries[key] = retry
                else:
                    retries.pop(key, None)   # biten yeniden denemenin kaydını sil

        if done:
            forget_run_keys(job, state["folder"])   # şifreli yedek: şifre artık makinede tutulmaz
            # Katalog: kaynakta ne değişti (normal çalışmada bütün liste, yeniden denemede sadece denenenler)
            listed = state["listed"]
            record_catalog(job, key, state["folder"], listed if listed is not None else state["paths"], listed is not None)
            save_state()   # yeni yeniden deneme (ya da silinen kayıt) servis yeniden başlasa da kaybolmasın
            recycle_free_space(job)   # geri dönüşüm: yedeğin sonunda da diskteki boş yere bak
            failed_count = len(state["failed_paths"])
            if failed_count == 0:
                log.info("log.job_done", source=job["source"], target=job["target"])
            elif retry:
                total = get_retry(job)["count"]
                log.warning("log.job_retry_scheduled", failed=failed_count, source=job["source"], target=job["target"],
                            attempt=total - retry["left"], total=total, delay=get_retry(job)["delay"])
            else:
                log.error("log.job_failed", failed=failed_count, source=job["source"], target=job["target"])


SPEED_WINDOW = 20   # hız, son bu kadar saniyedeki ilerlemeden hesaplanır


def measure_speed(info):
    """Dosyanın o anki aşamadaki hızı (bayt/sn): son SPEED_WINDOW saniyede ilerleyen / geçen süre. Aşama değişince
    (sıkıştırma -> kontrol -> kopyalama ...) ölçüm sıfırdan başlar. Ölçüm 2 saniyeden kısaysa hız yazılmaz (panel
    tahmin göstermez). "idle": son ilerlemeden beri geçen saniye (panel uzun süre ilerleme yoksa uyarır).
    Gönderilen kopya döner."""
    now = time.monotonic()
    copied = info.get("copied", 0) or 0
    stage = info.get("status")
    samples = info.get("_samples")
    if samples is None or info.get("_stage") != stage or copied < samples[-1][1]:
        samples = info["_samples"] = [(now, copied)]
        info["_stage"] = stage
        info["_moved"] = now
    else:
        if copied != samples[-1][1]:
            info["_moved"] = now
        samples.append((now, copied))
        while len(samples) > 2 and now - samples[1][0] >= SPEED_WINDOW:
            samples.pop(0)
    t0, c0 = samples[0]
    info["speed"] = (copied - c0) / (now - t0) if now - t0 >= 2 else None
    info["idle"] = int(now - info["_moved"])
    return {k: v for k, v in info.items() if not k.startswith("_")}


# ---- Yerel hedeflerde silinme izleme (local_watch.py) ----
local_watcher = None


def start_local_watch():
    """Hedefi yerel ya da ağdaki klasör olan işlerin yedekleri panelin dışından silinirse sunucuya bildirilir"""
    global local_watcher
    import local_watch
    local_watcher = local_watch.LocalWatch(SimpleNamespace(
        jobs=lambda: list(jobs), lp=lp, FOLDER_PATTERN=FOLDER_PATTERN, TEMP_SUFFIX=TEMP_SUFFIX,
        RECYCLE_DIR=RECYCLE_DIR, VERSION_RE=VERSION_RE, DATA_DIR=os.path.dirname(STATE_PATH),
        api_call=lambda path, body: api_call(path, body), log=log, stopping=stopping))
    local_watcher.start()


def build_status():
    """Servisin anlık durumunu hazırlar: status.json'a da API'ye de bu gider."""
    with running_lock:
        job_list = []
        for job in jobs:
            key = (job["source"], job["target"])
            last_run = last_runs.get(key)
            entry = {
                "id": job.get("id"),   # işin API'deki kalıcı numarası: API durumu işle bu numarayla eşleştirir
                "source": job["source"],
                "target": job["target"],
                "schedule": job["schedule"],
                "state": "idle",
                "pending": 0,
                "last_run": last_run.isoformat(timespec="seconds") if last_run else None,
                "retry_at": None,
                "retries_left": None,
                "last_error": last_errors.get(key),
                "total": 0,
                "last_result": last_results.get(key)
            }
            if key in running:
                entry["state"] = "running"
                entry["pending"] = running[key]["pending"]
                entry["total"] = running[key]["total"]
            elif key in access_problems:
                entry["state"] = "waiting_access"
                entry["last_error"] = access_problems[key]["error"]
            elif key in retries and not retries[key].get("started"):
                entry["state"] = "waiting_retry"
                entry["retry_at"] = datetime.fromtimestamp(retries[key]["at"]).isoformat(timespec="seconds")
                entry["retries_left"] = retries[key]["left"]
            if key in recycle_low:
                entry["recycle_low"] = recycle_low[key]   # geri dönüşüm: diskte yer açılamadı mı (API sorun açar)
            job_list.append(entry)

        data = {
            "updated": now_text(),
            "os": platform.system(),   # "Windows" / "Linux"
            "system": system_name(),   # "Windows 11 Pro 24H2": panelde makinenin adının altında görünür
            "version": VERSION,        # servisin sürümü (panelde sistemin yanında)
            "compressions": COMPRESSIONS,   # servisin yapabildiği sıkıştırmalar (panel 7z'yi buna göre açar)
            "features": FEATURES,   # servisin yapabildiği diğer şeyler (geri dönüşüm klasörü)
            "config_errors": list(config_errors),
            "jobs": job_list,
            "active": [measure_speed(info) for info in active.values()],
            "watch": local_watcher.status() if local_watcher else {}   # yerel hedeflerin silinme izlemesi
        }
    return data


system_name_cache = None


def system_name():
    """İşletim sisteminin adı ve sürümü: "Windows 11 Pro 24H2". Windows 11 kayıt defterinde de "Windows 10" yazar;
    yapı numarası 22000 ve üstüyse Windows 11'dir."""
    global system_name_cache
    if system_name_cache is None:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                name = winreg.QueryValueEx(key, "ProductName")[0]
                build = int(winreg.QueryValueEx(key, "CurrentBuildNumber")[0])
                try:
                    release = winreg.QueryValueEx(key, "DisplayVersion")[0]   # "24H2" (eski Windows'ta yok)
                except OSError:
                    release = ""
            if build >= 22000:
                name = name.replace("Windows 10", "Windows 11")
            system_name_cache = (name + " " + release).strip()
        except (OSError, ValueError):
            system_name_cache = platform.platform(terse=True)
    return system_name_cache


def write_status(data):
    """Durumu status.json'a yazar (her saniye)."""
    try:
        write_json(STATUS_PATH, data)
    except OSError:
        pass   # dosya o an başka bir program tarafından kilitliyse bir sonraki saniye yazılır


def report_logs():
    """Biriken yeni log satırlarını API'ye gönderir; gönderilenler kuyruktan silinir."""
    pending = api_log_handler.pending
    if machine is None or not pending:
        return
    entries = list(pending)
    request = urllib.request.Request(
        API_URL + "/logs",
        data=json.dumps(entries, ensure_ascii=False).encode("utf-8"),
        headers=machine_headers(),
        method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=3, context=API_SSL):
            pass
    except (OSError, ValueError):
        return   # gönderilemedi: satırlar kuyrukta kalır, bir sonraki seferde tekrar denenir
    for _ in range(len(entries)):
        pending.popleft()


def api_post(path, data, content_type="application/json"):
    """API'ye POST gönderir. data: bayt ya da açık dosya (dosya parça parça gönderilir)."""
    request = urllib.request.Request(API_URL + path, data=data, method="POST",
                                     headers=machine_headers(content_type))
    if hasattr(data, "read"):
        request.add_header("Content-Length", str(os.fstat(data.fileno()).st_size))
    with urllib.request.urlopen(request, timeout=60, context=API_SSL):
        pass


def inside_rel(path):
    """Hedefin içinde kalan bir yol mu: "alt/a.txt" gibi; ".." ya da tam yol olamaz, geri dönüşüm klasörü olamaz."""
    if not isinstance(path, str) or "\\" in path or "\0" in path:
        return False
    parts = path.split("/")
    return parts[0] != RECYCLE_DIR and all(p not in ("", ".", "..") for p in parts)


def restore_path_ok(path):
    """Geri yüklenecek yol hedefin içinde olmalı: "2026-12-07_02-00-00/alt/a.txt" (tarihsiz işte "alt/a.txt" ya da
    "alt/a~2026-12-07_02-00-00.txt"); ".." ya da tam yol olamaz."""
    return inside_rel(path)


def handle_restores():
    """API'deki bekleyen geri yükleme isteklerini yerine getirir (bütün hedef türleri için aynı)."""
    if machine is None:
        return
    try:
        request = urllib.request.Request(API_URL + "/restore/pending", headers=machine_headers())
        with urllib.request.urlopen(request, timeout=5, context=API_SSL) as response:
            requests_ = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return   # API'ye ulaşılamadı: bir sonraki turda tekrar sorulur

    for r in requests_:
        base = "/restore/requests/%d" % r["id"]
        try:
            # Hedef türü ne olursa olsun aynı akış: listeyi ya da dosyayı hedeften al, API'ye gönder
            target = get_target({"target": r["target"], "target_type": r["target_type"]})
            if r["kind"] == "file" and not restore_path_ok(r.get("path")):
                # İkinci kontrol (API de bakar): sadece bir yedeğin tarih klasörünün içindeki dosya; hedefin dışı olmaz
                raise ServiceError("error.restore_path_invalid", path=str(r.get("path")))
            if r["kind"] == "delete":
                # Silinen işin eski yedekleri: servisin kendi tarih klasörleri silinir (yoksa atlanır). Tarihsiz işte
                # sunucu dosyaların gerçek adlarını verir (düz ve tarihli adlar, şifre dosyaları)
                items = [f for f in r.get("files") or [] if isinstance(f, str)]
                folders = [f for f in items if FOLDER_PATTERN.match(f)]
                files = [f for f in items if not FOLDER_PATTERN.match(f) and inside_rel(f)]
                if local_watcher:
                    local_watcher.expect(r["target"], folders + files)   # servisin kendi silmesi: silinme sayılmaz
                for folder in folders:
                    target.remove_folder(folder)
                for rel in files:
                    target.remove_file(rel)
                api_post(base + "/done", b"{}")
                log.info("log.archive_deleted", target=r["target"], count=len(folders) + len(files))
            elif r["kind"] == "list":
                files = [f for f in target.list() if not f["path"].rsplit("/", 1)[-1].startswith(KEY_FILE_PREFIX)]
                api_post(base + "/list", json.dumps(files, ensure_ascii=False).encode("utf-8"))
                log.info("log.restore_list_sent", target=r["target"], count=len(files))
            else:
                # Dosyayı geçici dosyaya al, API'ye gönder, geçici dosyayı sil
                temp = os.path.join(tempfile.gettempdir(), "bksvc-restore-" + secrets.token_hex(4) + TEMP_SUFFIX)
                try:
                    target.download(r["path"], temp)
                    with open(lp(temp), "rb") as f:
                        api_post(base + "/file", f, "application/octet-stream")
                finally:
                    if os.path.exists(lp(temp)):
                        os.remove(lp(temp))
                log.info("log.restore_file_sent", target=target.display(r["path"]))
        except Exception as error:
            log.exception("log.restore_failed", id=r["id"])
            try:
                api_post(base + "/error", json.dumps({"error": error_info(error)}, ensure_ascii=False, default=str).encode("utf-8"))
            except OSError:
                pass


def check_source_path(path):
    """İş formundaki kaynak klasör bu makinede kullanılabilir mi: "ok", "missing" (yok), "not_folder" (klasör değil),
    "no_access" (servis okuyamıyor), "not_absolute" (tam yol değil) ya da "system" (sistem klasörü).
    Windows'ta servis SYSTEM hesabıyla çalışır:
    kullanıcının bağladığı ağ sürücüleri (Z: gibi) ona görünmez, onlar için \\\\sunucu\\paylasim yazılmalı."""
    path = path.strip()
    if not os.path.isabs(path):
        return "not_absolute"
    if in_system_folder(path):
        return "system"
    if not os.path.exists(lp(path)):
        return "missing"
    if not os.path.isdir(lp(path)):
        return "not_folder"
    try:
        with os.scandir(lp(path)) as entries:
            next(entries, None)
    except OSError:
        return "no_access"
    return "ok"


def handle_path_checks():
    """API'deki bekleyen kaynak klasör kontrollerini yapar (paneldeki iş formu sorar)."""
    if machine is None:
        return
    try:
        request = urllib.request.Request(API_URL + "/machine/path-checks", headers=machine_headers())
        with urllib.request.urlopen(request, timeout=5, context=API_SSL) as response:
            checks = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return   # API'ye ulaşılamadı: bir sonraki turda tekrar sorulur
    for check in checks:
        try:
            result = check_source_path(check["path"])
        except Exception:
            result = "no_access"
        try:
            body = json.dumps({"result": result}).encode("utf-8")
            request = urllib.request.Request(API_URL + "/machine/path-checks/" + urllib.parse.quote(check["id"]),
                                             data=body, method="POST",
                                             headers=dict(machine_headers(), **{"Content-Type": "application/json"}))
            urllib.request.urlopen(request, timeout=5, context=API_SSL).close()
        except OSError:
            pass


# ---------------- Otomatik güncelleme ----------------
# Sunucuya yeni sürüm konunca API "update" zili çalar (ya da 5 dakikalık sigortada /machine/sync sürümleri söyler,
# servis açılınca da bir kez sorulur). Servis:
#   1. imza dosyasını alır, RELEASE_PUBLIC_KEY ile kontrol eder (tutmazsa kurmaz: sunucu ele geçse bile sahte sürüm
#      kurulamaz), sürüm kendisininkinden yeni değilse bir şey yapmaz;
#   2. uygun anı bekler: süren yedek ya da geri yükleme yok, önümüzdeki UPDATE_QUIET_MINUTES'ta planlı yedek de yok;
#   3. API'den sıra ister: aynı anda en fazla UPDATE_SLOTS makine güncellenir (binlerce makine aynı anda indirmesin;
#      sıra doluysa API "şu kadar sonra tekrar sor" der). Panelden "Şimdi güncelle" sıra ve planlı yedek beklemez;
#      sıra gelince yeni yedek başlatmaz;
#   4. paketi indirir, özetini (sha256) imzadakiyle karşılaştırır, kurulumu sessiz çalıştırır. Kurulum servisi
#      durdurur, dosyaları yeniler, yeniden başlatır (kimlik ve ayarlar korunur, kod sorulmaz).
# Aynı sürüm başarısız olduysa UPDATE_RETRY_SECONDS geçmeden tekrar denenmez (panelden "Şimdi güncelle" hariç).
UPDATE_DIR = os.path.join(DATA_DIR, "update")   # indirilen kurulum dosyası (sadece SYSTEM girebilir)
RELEASE_PUBLIC_KEY = "1krwpv/rAXW0Gqwdu8vwG3FRtwDK/bldy047aUCZyeo="   # tools/release_sign.py keygen yazar; boşsa otomatik güncelleme kapalı
UPDATE_QUIET_MINUTES = 10           # bu kadar dakika içinde planlı yedek varsa güncelleme onu bekler
UPDATE_QUIET_GIVE_UP = 2 * 3600     # bu kadar beklenip boş an gelmediyse (sık çalışan iş) sadece "süren iş yok" yeter
UPDATE_RETRY_SECONDS = 6 * 3600
UPDATE_OS = "windows" if platform.system() == "Windows" else "linux"
UPDATE_STATE = os.path.join(UPDATE_DIR, "update.json")   # denenen sürüm ve zamanı
# Kurulum yeni sürümün gerçekten açıldığını bu işaretten anlar (servis açılınca yazar); yoksa eski sürümü geri koyar ve
# UPDATE_ROLLED_BACK'e denenen sürümü yazar. Servis açılınca onu görür, loglar ve API'ye bildirir (dağıtım sayacı).
UPDATE_ROLLED_BACK = os.path.join(BASE_DIR, "update-rolled-back.flag")
rollback_report = None              # API'ye bildirilecek geri dönüş (sürüm)
update_wanted = threading.Event()   # sürüme bakılsın (zil, sigorta, açılış)
update_force = threading.Event()    # panelden "Şimdi güncelle"
updating = threading.Event()        # kurulum başlamak üzere: yeni yedek başlatılmaz
restore_busy = False                # geri yükleme / klasör kontrolü yapılıyor
bad_signatures = set()              # imzası tutmayan sürümler (bir kez loglanır)


def version_tuple(text):
    try:
        return tuple(int(part) for part in str(text).split("."))
    except ValueError:
        return None


def newer_version(version):
    new, own = version_tuple(version), version_tuple(VERSION)
    return new is not None and own is not None and new > own


def release_valid(info):
    """İmza dosyası bu işletim sistemi için mi ve RELEASE_PUBLIC_KEY ile imzalanmış mı."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        if info.get("os") != UPDATE_OS or not re.fullmatch(r"[0-9a-f]{64}", info.get("sha256") or ""):
            return False
        text = "BYKUP-RELEASE-1\n%s\n%s\n%s\n" % (info["os"], info["version"], info["sha256"])
        Ed25519PublicKey.from_public_bytes(base64.b64decode(RELEASE_PUBLIC_KEY)).verify(
            base64.b64decode(info["signature"]), text.encode("utf-8"))
        return True
    except (InvalidSignature, KeyError, TypeError, ValueError):
        return False


def update_wait(seconds):
    """Bekler; panelden "Şimdi güncelle" gelirse ya da servis durursa erken biter."""
    end = time.time() + seconds
    while time.time() < end and not stopping.is_set() and not update_force.is_set():
        time.sleep(1)


def download_release(info, path):
    """Paketi indirir ve özetini kontrol eder. False: indirilemedi ya da paket imzadakiyle aynı değil."""
    digest = hashlib.sha256()
    request = urllib.request.Request(API_URL + "/downloads/" + urllib.parse.quote(info["file"]))
    with urllib.request.urlopen(request, timeout=60, context=API_SSL) as response, open(path, "wb") as f:
        for block in iter(lambda: response.read(1 << 20), b""):
            digest.update(block)
            f.write(block)
    return digest.hexdigest() == info["sha256"]


def job_due_soon():
    """Önümüzdeki UPDATE_QUIET_MINUTES içinde zamanı gelecek bir yedek var mı (güncelleme onu geciktirmesin)."""
    later = datetime.now() + timedelta(minutes=UPDATE_QUIET_MINUTES)
    with running_lock:
        return any(is_due(job, (job["source"], job["target"]), later) for job in jobs)


def update_slot(version, release=False, reason=None):
    """API'den güncelleme sırası ister (aynı anda en fazla UPDATE_SLOTS makine indirir) ya da sırayı bırakır.
    reason: başarısızlığın sebebi (API dağıtımı durdurup durdurmayacağına bakar). True: sıra geldi / bırakıldı;
    sayı: o kadar saniye sonra tekrar sor. Eski API'de (adres yok) sıra beklenmez: True."""
    path = "/machine/update/release" if release or reason else "/machine/update/slot"
    body = {"version": version, "os": UPDATE_OS, "failed": bool(reason), "reason": reason}
    request = urllib.request.Request(API_URL + path, data=json.dumps(body).encode("utf-8"),
                                     headers=machine_headers(), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10, context=API_SSL) as response:
            answer = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return True if error.code == 404 else 120
    except (OSError, ValueError):
        return 120
    if release or reason or answer.get("granted"):
        return True
    return max(30, min(600, int(answer.get("retry") or 120)))


def try_update(force):
    if machine is None or not RELEASE_PUBLIC_KEY:
        return
    request = urllib.request.Request(API_URL + "/machine/update", headers=machine_headers())
    try:
        with urllib.request.urlopen(request, timeout=10, context=API_SSL) as response:
            info = json.loads(response.read().decode("utf-8")).get(UPDATE_OS)
    except (OSError, ValueError, AttributeError):
        return   # API'ye ulaşılamadı (ya da eski API): bir sonraki zilde / sigortada
    if not isinstance(info, dict) or not newer_version(info.get("version")):
        return
    version = info["version"]
    if not release_valid(info):
        if version not in bad_signatures:
            bad_signatures.add(version)
            log.error("log.update_bad_signature", version=version)
            update_slot(version, reason="bad_signature")   # API dağıtımı durdurur, sunucunun sahibine haber verir
        return
    try:
        tried = read_json(UPDATE_STATE)
    except (OSError, ValueError):
        tried = {}
    if (not force and isinstance(tried, dict) and tried.get("version") == version
            and time.time() - (tried.get("at") or 0) < UPDATE_RETRY_SECONDS):
        return
    log.info("log.update_found", version=version)
    # Uygun anı bekle: süren yedek / geri yükleme yok, önümüzdeki UPDATE_QUIET_MINUTES'ta da planlı yedek yok
    # (sık çalışan işte bu an hiç gelmeyebilir: UPDATE_QUIET_GIVE_UP sonra sadece "süren iş yok" yeter). Sonra API'den
    # sıra istenir. Panelden "Şimdi güncelle" (force) sıra ve planlı yedek beklemez, sadece süren işin bitmesini bekler.
    waiting_since = time.time()
    while True:
        if stopping.is_set():
            return
        force = force or update_force.is_set()
        update_force.clear()
        with running_lock:
            busy = bool(running) or restore_busy
        quiet = force or time.time() - waiting_since > UPDATE_QUIET_GIVE_UP or not job_due_soon()
        if not busy and quiet:
            answer = True if force else update_slot(version)
            if answer is True:
                with running_lock:   # sıra beklerken yedek başlamış olabilir
                    if not running and not restore_busy:
                        updating.set()   # bundan sonra yeni yedek başlamaz
                        break
                if not force:
                    update_slot(version, release=True)
                answer = 30
        else:
            answer = 30
        update_wait(answer + random.uniform(0, 10))
    try:
        os.makedirs(UPDATE_DIR, exist_ok=True)
        package = os.path.join(UPDATE_DIR, os.path.basename(info["file"]))
        if not download_release(info, package):
            raise ServiceError("error.update_package_mismatch")
        write_json(UPDATE_STATE, {"version": version, "at": time.time()})
        log.info("log.update_started", version=version)
        start_installer(package, version)
    except Exception as error:
        updating.clear()
        update_slot(version, reason=getattr(error, "code", None) or type(error).__name__)   # sıra sonrakine geçsin
        log.error("log.update_failed", version=version, error=error_info(error))
        return
    # Kurulum servisi birazdan durdurur. Durdurmadıysa kurulum başarısız olmuştur: servis çalışmaya devam eder
    stopping.wait(15 * 60)
    if not stopping.is_set():
        updating.clear()
        update_slot(version, reason="error.update_timeout")
        log.error("log.update_failed", version=version, error={"code": "error.update_timeout"})


def update_loop():
    """Ayrı thread: yeni sürüm var mı (zil, sigorta, açılıştan bir dakika sonra), varsa kurar."""
    global rollback_report
    stopping.wait(60)
    update_wanted.set()
    while not stopping.is_set():
        if rollback_report and machine is not None and update_slot(rollback_report, reason="rolled_back") is True:
            rollback_report = None
        if not update_wanted.wait(5):
            continue
        update_wanted.clear()
        force = update_force.is_set()
        update_force.clear()
        try:
            try_update(force)
        except Exception:
            log.exception("log.update_failed", version="?")


def update_finished():
    """Açılışta: önceki güncelleme bitti mi (sürüm denenene eşitse "güncellendi"; kurulum eski sürüme döndüyse
    "geri dönüldü"), indirilen paket silinir, "açıldım" işareti yazılır (kurulum bunu bekler)."""
    global rollback_report
    try:
        with open(UPDATE_ROLLED_BACK, encoding="utf-8") as f:
            rollback_report = f.read().strip() or "?"
        os.remove(UPDATE_ROLLED_BACK)
        log.error("log.update_rolled_back", version=rollback_report, current=VERSION)
    except OSError:
        pass
    try:
        with open(os.path.join(BASE_DIR, "started-%s.flag" % VERSION), "w", encoding="utf-8") as f:
            f.write(VERSION)
    except OSError:
        pass
    try:
        tried = read_json(UPDATE_STATE)
    except (OSError, ValueError):
        return
    if isinstance(tried, dict) and tried.get("version") == VERSION and not tried.get("done"):
        log.info("log.update_done", version=VERSION)
        tried["done"] = True
        try:
            write_json(UPDATE_STATE, tried)
        except OSError:
            pass
    for name in ("superbackup-linux.tar.gz", "superbackup-setup.exe", "install.sh"):   # indirilen paket
        try:
            os.remove(os.path.join(UPDATE_DIR, name))
        except OSError:
            pass


def start_installer(package, version):
    """Windows: kurulum dosyası sessiz çalışır (/VERYSILENT). Servisten bağımsız süreç olarak başlar: kurulum servisi
    durdurunca kendisi de kapanmasın."""
    flags = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    args = [package, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LOG=" + os.path.join(UPDATE_DIR, "setup.log")]
    try:
        subprocess.Popen(args, creationflags=flags | 0x01000000, close_fds=True)   # + CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        subprocess.Popen(args, creationflags=flags, close_fds=True)   # servis bir iş nesnesinde değil / ayrılamıyor


if RELEASE_PUBLIC_KEY:
    FEATURES.append("update")   # panel "Güncelle" düğmesini sadece bunu yapabilen serviste gösterir


def restore_loop():
    """Ayrı thread: geri yükleme isteklerine ve kaynak klasör kontrollerine bakar (yedeklemeyi bekletmesin diye).
    Zil çalınca hemen. WebSocket bağlıyken kendisi sormaz: 5 dakikalık sigortayı ana döngünün /machine/sync isteği
    yapar (bekleyen varsa bu thread'i uyandırır). Bağlı değilken STATUS_REPORT_SECONDS'ta bir sorar."""
    last_check = 0
    while not stopping.is_set():
        restore_waiting.wait(1)
        if stopping.is_set():
            break
        if restore_waiting.is_set() or (not ws_connected.is_set() and time.time() - last_check >= STATUS_REPORT_SECONDS):
            restore_waiting.clear()
            last_check = time.time()
            global restore_busy
            restore_busy = True   # güncelleme bunun bitmesini bekler
            try:
                handle_restores()
                handle_path_checks()
            finally:
                restore_busy = False


def send_status_ws(data):
    """Durumu WebSocket'ten gönderir, sadece değiştiyse (gönderim zamanı "updated" sayılmaz) ya da yeni bağlanıldıysa.
    True: WebSocket bağlı (gönderildi ya da gerek yoktu). False: bağlı değil ya da gönderilemedi, çağıran durumu
    normal istekle (POST /status) gönderir."""
    global ws_sent_status
    ws = ws_conn
    if ws is None or not ws_connected.is_set():
        return False
    lasting = {key: value for key, value in data.items() if key != "updated"}
    if lasting == ws_sent_status and not status_resend.is_set():
        return True
    try:
        ws.send(json.dumps({"type": "status", "data": data}, ensure_ascii=False))
    except Exception:
        return False
    status_resend.clear()
    ws_sent_status = lasting
    return True


def ws_url():
    # https://sunucu -> wss://sunucu/machine/ws (http ise ws://)
    scheme, rest = API_URL.split("://", 1)
    return ("wss://" if scheme == "https" else "ws://") + rest.rstrip("/") + "/machine/ws"


def ws_listen():
    """Ayrı thread: sunucuya WebSocket ile bağlanır ve zili dinler. Bağlanınca her şey bir kez sorulur (kopukken
    kaçanlar için). Bağlantı koparsa 1, 2, 4... en fazla WS_RETRY_MAX saniye bekleyip yeniden bağlanır; rastgele pay,
    sunucu yeniden başlayınca bütün makineler aynı saniyede bağlanmasın diye. Bağlanamazsa servis eskisi gibi sorar."""
    global ws_conn
    delay = 1
    while not stopping.is_set():
        if machine is None or not API_URL:
            stopping.wait(5)   # makine henüz kaydolmadı
            continue
        connected_at = None
        try:
            headers = [name + ": " + value for name, value in machine_headers().items() if name.startswith("X-")]
            ws = websocket.create_connection(ws_url(), header=headers, timeout=10, sslopt={"context": API_SSL})
        except Exception:
            ws = None
        if ws is not None:
            connected_at = time.time()
            ws_conn = ws
            ws_connected.set()
            jobs_changed.set()      # bağlanınca tam eşitleme
            restore_waiting.set()
            status_resend.set()
            try:
                last_ping = last_heard = time.time()
                while not stopping.is_set():
                    if time.time() - last_ping >= WS_PING_SECONDS:
                        ws.send("ping")
                        last_ping = time.time()
                    # En fazla 5 sn bekle (servis durursa çabuk fark etsin), ama bir sonraki ping zamanını geçme
                    ws.settimeout(max(0.5, min(5, WS_PING_SECONDS - (time.time() - last_ping))))
                    try:
                        text = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        text = None
                    if text:
                        last_heard = time.time()
                        kind = json.loads(text).get("type")
                        if kind == "jobs":
                            jobs_changed.set()
                        elif kind in ("restore", "path_check"):
                            restore_waiting.set()
                        elif kind == "remove":
                            remove_check.set()
                        elif kind in ("update", "update_now"):
                            if kind == "update_now":
                                update_force.set()   # panelden: dağıtma beklemesi yok
                            update_wanted.set()
                    elif text == "":
                        break   # sunucu bağlantıyı kapattı
                    if time.time() - last_heard > WS_DEAD_SECONDS:
                        break   # sunucudan ses yok: bağlantı ölü
            except Exception:
                pass   # bağlantı koptu
            finally:
                ws_connected.clear()
                ws_conn = None
                try:
                    ws.close()
                except Exception:
                    pass
        if connected_at is not None and time.time() - connected_at > WS_RETRY_MAX:
            delay = 1   # uzun süre bağlı kaldı: bekleme baştan başlar
        stopping.wait(delay + random.uniform(0, delay / 2))
        delay = min(delay * 2, WS_RETRY_MAX)


def report_status(data):
    """Durumu API'ye gönderir; panel buradan okur. Cevapta "remove" varsa makine panelden kaldırılmıştır:
    servis kendini makineden kaldırır."""
    if machine is None:
        return
    request = urllib.request.Request(
        API_URL + "/status",
        data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
        headers=machine_headers(),
        method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=3, context=API_SSL) as response:
            answer = json.loads(response.read().decode("utf-8") or "{}")
    except (OSError, ValueError):
        return   # API'ye ulaşılamıyorsa bu zaten sync_from_api() tarafından loglanıyor
    if isinstance(answer, dict) and answer.get("remove"):
        start_self_removal()


def load_history():
    try:
        data = read_json(HISTORY_PATH)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as error:
        log.error("log.history_unreadable", error=error_info(error))
        return
    if isinstance(data, list):
        history.extend(data)


def write_history():
    """history değiştiyse history.json'a yazar."""
    global history_dirty
    with running_lock:
        if not history_dirty:
            return
        data = list(history)
        history_dirty = False

    try:
        write_json(HISTORY_PATH, data)
    except OSError:
        with running_lock:
            history_dirty = True   # yazılamadı, bir sonraki saniye tekrar denenir


# ---------------- Kilitli veri klasörü ----------------
def lock_data_dir():
    """DATA_DIR'i oluşturur ve izinlerini "sadece SYSTEM" yapar (sahibi de SYSTEM). İçindeki dosyalar ve klasörler
    bu izni miras alır. Kurulmuş servis (SYSTEM) her açılışta çağırır."""
    os.makedirs(DATA_DIR, exist_ok=True)
    if not INSTALLED:
        return
    import ntsecuritycon
    import win32security
    system = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid)
    dacl = win32security.ACL()
    dacl.AddAccessAllowedAceEx(win32security.ACL_REVISION,
                               ntsecuritycon.OBJECT_INHERIT_ACE | ntsecuritycon.CONTAINER_INHERIT_ACE,
                               ntsecuritycon.FILE_ALL_ACCESS, system)
    # PROTECTED: üst klasörden (C:\ProgramData) izin miras alınmasın, sadece bu liste geçerli olsun
    win32security.SetNamedSecurityInfo(
        DATA_DIR, win32security.SE_FILE_OBJECT,
        win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION
        | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
        system, None, dacl, None)


def move_in(source, name):
    """Dosyayı DATA_DIR'e taşır: kopyalayıp asıl dosyayı siler. (Kopyalanan dosya DATA_DIR'in iznini alır;
    yerinden taşınan dosya eski izinlerini koruyacağı için taşıma yerine kopyalama.)"""
    target = os.path.join(DATA_DIR, name)
    if not os.path.exists(target) or name in HANDOFF_FILES:
        shutil.copyfile(source, target)
    os.remove(source)


def take_handoff():
    """Kurulumun BASE_DIR'e bıraktıklarını DATA_DIR'e taşır. Eski sürümden (veriler Program Files'ta) kalan kimlik,
    ayarlar ve durum dosyaları da taşınır; eski loglar ve eski token dosyaları silinir."""
    if DATA_DIR == BASE_DIR:
        return
    if os.path.isfile(os.path.join(BASE_DIR, "enroll.json")):
        # Yeni kurulum koduyla kuruldu: makine bu kodla yeni kimlik alacak, eski kimlik silinir
        for name in ("machine.json",):
            for folder in (DATA_DIR, BASE_DIR):
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass
    for name in HANDOFF_FILES + ("machine.json", "config.json", "state.json", "history.json"):
        source = os.path.join(BASE_DIR, name)
        if os.path.isfile(source):
            move_in(source, name)
    for name in ("status.json", "machine.json.old"):
        try:
            os.remove(os.path.join(BASE_DIR, name))
        except OSError:
            pass
    remove_old_files(BASE_DIR, DATA_DIR)   # hedef türlerinin eski dosyaları (makinede tutulan eski token'lar)
    shutil.rmtree(os.path.join(BASE_DIR, "logs"), ignore_errors=True)


def load_api_url():
    """API'nin adresi DATA_DIR'deki server.json'da: {"api_url": "https://..."}"""
    global API_URL
    API_URL = read_json(SERVER_PATH)["api_url"]


# ---------------- Kendini kaldırma ----------------
# Panelden kaldırılan makine: API durumun cevabında "remove" der (report_status), servis kendini makineden kaldırır.
# Silmeden önce API'ye "kaldırıldım" der (tell_removed): makine hesaptan çıkar. Makinede elle kaldırılınca da söyler.
removal_started = False


def tell_api(path, body=None):
    """Servis kapanırken API'ye son bir haber (kaldırıldım / durduruldum). Kimlik ve adres henüz okunmadıysa okunur.
    İnternet yoksa olmaz."""
    global machine
    try:
        if API_URL is None:
            load_api_url()
        if machine is None:
            machine = read_json(MACHINE_PATH)
        request = urllib.request.Request(API_URL + path, data=json.dumps(body or {}).encode("utf-8"),
                                         headers=machine_headers(), method="POST")
        with urllib.request.urlopen(request, timeout=5, context=API_SSL):
            pass
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def tell_removed(code=None, via=None):
    """Kaldırılıyor: API'ye haber ver (makine hesaptan çıkar). code: elle kaldırmada kaldırma kodu; via: kod nereden
    girildi (tray: tepsi ikonu, apps: Windows Uygulamalar). İnternet yoksa olmaz; makine panelde ulaşılamıyor
    görünür, oradan kaldırılır."""
    tell_api("/machine/removed", {"code": code, "via": via} if code else {})


forced_removal_reported = False


def marked_for_deletion():
    """Servis zorla siliniyor mu: biri çalışırken "sc delete" dedi (Windows servisi kayıt defterinde DeleteFlag ile
    işaretler, servis durunca siler) ya da servis kaydı hiç kalmadı."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, "SYSTEM\\CurrentControlSet\\Services\\" + BackupService._svc_name_,
                            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            try:
                return winreg.QueryValueEx(key, "DeleteFlag")[0] == 1
            except FileNotFoundError:
                return False
    except FileNotFoundError:
        return True
    except OSError:
        return False


def check_forced_removal():
    """Servis kaldırma kodu olmadan zorla siliniyorsa hemen haber verir: makine hesaptan çıkar, "kodsuz kaldırıldı"
    bildirimi gider. Kaldırıcının kendi silmesi servis durduktan sonra olur, buraya gelmez."""
    global forced_removal_reported
    if not INSTALLED or forced_removal_reported or removal_started or not marked_for_deletion():
        return
    forced_removal_reported = True
    log.warning("log.forced_removal")
    tell_removed()   # internet yoksa haber gidemez: makine panelde "offline" görünür
    # Makinede yarım kurulum kalmasın: kaldırıcı sessizce çalıştırılır (program dosyaları, Uygulamalar'daki kayıt,
    # veri klasörü silinir)
    start_self_removal("log.forced_cleanup")


def publish_machine_id():
    """Makinenin numarasını Windows kayıt defterine yazar: kaldırıcı kaldırma kodunu bu makine için sorar.
    (Numara gizli değil; gizli anahtar veri klasöründe.)"""
    try:
        with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\SuperBackup", 0,
                                winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as key:
            winreg.SetValueEx(key, "MachineId", 0, winreg.REG_SZ, machine["id"])
    except OSError as error:
        log.error("log.registry_failed", error=error_info(error))


def start_self_removal(log_code="log.removal_started"):
    """Panelden kaldırıldı (ya da servis zorla siliniyor): kurulumun kaldırıcısını (unins000.exe) sessizce çalıştırır.
    Kaldırıcı servisi durdurur; servis kapanırken API'ye haber verip verilerini siler (uninstalling), sonra kaldırıcı
    program dosyalarını siler."""
    global removal_started
    if removal_started:
        return
    removal_started = True
    log.info(log_code)
    if not INSTALLED:
        return   # geliştirirken (python service.py) kaldırılacak bir kurulum yok
    uninstallers = sorted(glob.glob(os.path.join(BASE_DIR, "unins*.exe")))
    if not uninstallers:
        log.error("log.removal_failed", error="uninstaller not found")
        return
    # Kaldırıcı kod sormasın: panelden kaldırma notu (sadece SYSTEM görür) ve /PANELREMOVAL
    try:
        with open(PANEL_REMOVAL_FLAG, "w", encoding="utf-8"):
            pass
    except OSError:
        pass
    command = [uninstallers[-1], "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/PANELREMOVAL=1"]
    # Servisten bağımsız çalışsın: servis durunca kaldırıcı da kapanmasın
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, close_fds=True)
    except OSError:
        try:
            subprocess.Popen(command, creationflags=flags, close_fds=True)
        except OSError as error:
            log.error("log.removal_failed", error=error_info(error))


def uninstalling():
    """Kaldırıcı not bıraktıysa: API'ye haber ver, DATA_DIR'i (kimlik, ayarlar, loglar) sil. True: kaldırılıyor."""
    if not os.path.exists(UNINSTALL_FLAG):
        return False
    try:
        with open(UNINSTALL_FLAG, encoding="utf-8-sig") as f:
            code = f.read().strip()   # elle kaldırmada kaldırıcı kodu buraya yazar
    except OSError:
        code = ""
    via = "apps"   # kodu Uygulamalar'daki kaldırıcı sordu
    if not code and tray_removal_code:
        code, via = tray_removal_code, "tray"   # tepsiden kaldırmada kodu servis doğruladı
    tell_removed(code, via)   # silmeden önce: kimlik daha duruyor
    wipe_data()
    return True


def wipe_data():
    """Veri klasörünü (kimlik, ayarlar, loglar) siler: kaldırılırken"""
    logging.shutdown()   # log dosyası kapansın, silinebilsin
    shutil.rmtree(DATA_DIR, ignore_errors=True)


# ---------------- Tepsi ikonu (saatin yanında) ----------------
# Bilgisayara giriş yapan her kullanıcıda superbackup-tray.exe çalışır (kurulum Windows'un açılışta çalıştır
# listesine ekler). Tepsi programı dosyalara ve sunucuya kendisi dokunmaz (veri klasörü sadece SYSTEM'e açık): her
# şeyi bu servise sorar (named pipe). İstekler: {"cmd": "about"} ve {"cmd": "remove", "code": "..."}.
# Remove: kod sunucuda kontrol edilir, doğruysa kaldırmayı servis yapar (SYSTEM: Windows yönetici izni sorulmaz;
# yetkiyi paneldeki kaldırma kodu veriyor). Kod, servis "kaldırıldım" derken sunucuya gider ve harcanır.
PIPE_NAME = r"\\.\pipe\superbackup"
TRAY_EXE = os.path.join(BASE_DIR, "tray", "superbackup-tray.exe")
TRAY_START_TRIES = 30      # servis açılınca tepsiyi en fazla bu kadar kez dener (kurulum izinleri biraz sonra verir)
TRAY_START_GAP = 20        # denemeler arası saniye (ilk deneme de bu kadar sonra: el ile kurulum tepsiyi kendi açar)


def tray_sessions():
    """Oturumu açık (ekranı olan) kullanıcıların oturum numaraları ve hangilerinde tepsi zaten çalışıyor."""
    import win32ts
    active = {s["SessionId"] for s in win32ts.WTSEnumerateSessions(win32ts.WTS_CURRENT_SERVER_HANDLE)
              if s["State"] == win32ts.WTSActive and s["SessionId"] != 0}
    running = {p[0] for p in win32ts.WTSEnumerateProcesses(win32ts.WTS_CURRENT_SERVER_HANDLE)
               if str(p[2]).lower() == "superbackup-tray.exe"}
    return active, running


def start_tray_in(session_id):
    """Tepsiyi o oturumun kullanıcısının ekranında ve onun yetkisiyle açar (servis SYSTEM'dir, ekranı yoktur)."""
    import win32con
    import win32process
    import win32profile
    import win32ts
    token = win32ts.WTSQueryUserToken(session_id)
    try:
        env = win32profile.CreateEnvironmentBlock(token, False)
        startup = win32process.STARTUPINFO()
        startup.lpDesktop = "winsta0\\default"
        process, thread, _, _ = win32process.CreateProcessAsUser(
            token, TRAY_EXE, None, None, None, False,
            win32con.CREATE_UNICODE_ENVIRONMENT | win32con.CREATE_NEW_PROCESS_GROUP, env,
            os.path.dirname(TRAY_EXE), startup)
        process.Close()
        thread.Close()
    finally:
        token.Close()


def tray_keeper():
    """Ayrı thread: servis açılınca oturumu açık kullanıcılarda tepsi yoksa açar. Otomatik güncellemede kurulum
    tepsiyi kapatır ama geri açamaz (servisin içinden, ekransız çalışır); elle kurulumda kurulum kendisi açar,
    girişte de Windows açar. Hepsinde açık olunca ya da TRAY_START_TRIES dolunca biter. Tepsi aynı oturumda ikinci
    kez açılırsa kendini kapatır (Local\\SuperBackupTray)."""
    if not os.path.exists(TRAY_EXE):
        return
    failed = set()
    for _ in range(TRAY_START_TRIES):
        if stopping.wait(TRAY_START_GAP):
            return
        try:
            active, running = tray_sessions()
        except Exception:
            return   # oturumlar okunamıyor (eski Windows ya da yetki): girişte Windows açar
        missing = active - running
        if not missing:
            return
        for session_id in missing:
            try:
                start_tray_in(session_id)
                log.info("log.tray_started", session=session_id)
            except Exception as e:
                if session_id not in failed:   # izin henüz yoksa sonraki denemede tekrar
                    failed.add(session_id)
                    log.warning("log.tray_start_failed", session=session_id, error=str(e))
VERSION = "1.2.2"
last_contact = None   # sunucuyla en son ne zaman konuşuldu
tray_removal_code = None   # tepsiden kaldırmada doğrulanmış kod (servis kapanırken sunucuya gönderilir)
info_cache = {"at": 0, "data": None}   # sunucudan alınan makine bilgisi; 60 saniye saklanır


def api_call(path, body=None, timeout=10):
    """Servisin kimliğiyle API'ye istek (body varsa POST, yoksa GET): (durum kodu, cevap). Ağ hatasında OSError."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(API_URL + path, data=data, headers=machine_headers(),
                                     method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=API_SSL) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        try:
            answer = json.loads(error.read().decode("utf-8") or "{}")
        except ValueError:
            answer = {}
        return error.code, answer


def about():
    """Tepsideki About penceresinin bilgileri"""
    if machine is not None and time.time() - info_cache["at"] > 60:
        try:
            status, answer = api_call("/machine/info", timeout=5)
            if status == 200:
                info_cache.update(at=time.time(), data=answer)
        except (OSError, ValueError):
            pass
    info = info_cache["data"] or {}
    return {"version": VERSION, "service": "removing" if removal_started else "running", "server": API_URL,
            "account": info.get("account"), "name": info.get("name") or socket.gethostname(),
            "installed": info.get("created_at"), "linked": machine is not None and bool(info.get("account")),
            "last_contact": last_contact}


def remove_with_code(code):
    """Tepsiden Remove: kod sunucuda kontrol edilir; doğruysa (ya da makine artık hiçbir hesapta değilse) kaldırma
    başlar. Cevap: {"ok": true} ya da {"error": "invalid_code" | "blocked" | "unreachable"}."""
    global tray_removal_code
    if removal_started:
        return {"ok": True}
    code = "".join(ch for ch in str(code).upper() if ch.isalnum() or ch == "-")
    if machine is not None:
        try:
            status, answer = api_call("/removal-codes/check", {"machine_id": machine["id"], "code": code})
        except (OSError, ValueError):
            return {"error": "unreachable"}
        if status == 429:
            return {"error": "blocked"}
        if status != 200:
            return {"error": "invalid_code"}
        if answer.get("required", True):
            tray_removal_code = code
    log.info("log.tray_removal")
    # Pencere "kaldırıldı" yazabilsin diye kaldırıcı 2 saniye sonra başlar
    threading.Timer(2, start_self_removal, args=("log.removal_by_code",)).start()
    return {"ok": True}


PIPE_ACCESS = 0x0012018B   # kullanıcılara: okuma + yazma (FILE_WRITE_DATA) + ayar (FILE_WRITE_ATTRIBUTES); yeni kopya açma yok
FIRST_PIPE_INSTANCE = 0x00080000   # FILE_FLAG_FIRST_PIPE_INSTANCE: bu adla başka program önce pipe açtıysa açılmaz
REJECT_REMOTE_CLIENTS = 0x00000008   # PIPE_REJECT_REMOTE_CLIENTS: ağdan (SMB) bağlanılamaz


def pipe_server():
    """Ayrı thread: tepsi programının isteklerini dinler. Sadece bu bilgisayarda oturum açmış kullanıcılar
    bağlanabilir: ağdan bağlantı kabul edilmez. Kullanıcılar pipe'ın yeni bir kopyasını açamaz (yoksa biri araya girip
    tepsinin gönderdiği kaldırma kodunu alabilirdi); servis her an bir kopyayı açık tutar ki ad hep onda kalsın."""
    import win32file
    import win32pipe
    import win32security
    security = win32security.SECURITY_ATTRIBUTES()
    # NU (ağdan giriş): yasak. SY: SYSTEM, BA: yöneticiler (tam yetki); IU: bu bilgisayarda oturum açmış kullanıcılar
    security.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        "D:P(D;;GA;;;NU)(A;;GA;;;SY)(A;;GA;;;BA)(A;;0x%08x;;;IU)" % PIPE_ACCESS, win32security.SDDL_REVISION_1)

    def create(first):
        return win32pipe.CreateNamedPipe(
            PIPE_NAME, win32pipe.PIPE_ACCESS_DUPLEX | (FIRST_PIPE_INSTANCE if first else 0),
            win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_READMODE_MESSAGE | win32pipe.PIPE_WAIT | REJECT_REMOTE_CLIENTS,
            win32pipe.PIPE_UNLIMITED_INSTANCES, 65536, 65536, 0, security)

    pipe = None
    while not stopping.is_set():
        try:
            if pipe is None:
                pipe = create(True)
        except Exception:
            log.exception("log.pipe_failed")
            time.sleep(5)
            continue
        try:
            win32pipe.ConnectNamedPipe(pipe, None)
            _, data = win32file.ReadFile(pipe, 65536)
            request = json.loads(data.decode("utf-8"))
            answer = remove_with_code(request.get("code") or "") if request.get("cmd") == "remove" else about()
            win32file.WriteFile(pipe, json.dumps(answer).encode("utf-8"))
            win32file.FlushFileBuffers(pipe)
        except Exception:
            pass   # tepsi bağlantıyı yarıda kesti: bir sonrakini bekle
        try:
            following = create(False)   # eskisi kapanmadan yenisi: ad bir an bile boşta kalmasın
        except Exception:
            following = None
        try:
            win32pipe.DisconnectNamedPipe(pipe)
        except Exception:
            pass
        win32file.CloseHandle(pipe)
        pipe = following


# ---------------- Beklenmedik kapanma ----------------
# Servis çalışırken RUNNING_FLAG durur, düzgün kapanınca (durdurma, bilgisayarın kapanması, güncelleme) silinir.
# Servis açılırken not hâlâ duruyorsa önceki çalışma düzgün bitmemiştir:
# - bilgisayar o zamandan beri yeniden açıldıysa: düzgün kapanmadan yeniden başladı (elektrik kesintisi, donma,
#   güç tuşuyla kapatma) -> power_loss
# - açılmadıysa: servis bilgisayar açıkken kapandı (zorla öldürüldü ya da çöktü; Windows kurtarma ayarıyla yeniden
#   başlattı) -> crashed
# API'ye bildirilir (log, olay, bildirim); internet yoksa bağlantı gelince.
unclean_stop = None   # bildirilecek sebep (crashed / power_loss); bildirilince None


def check_previous_run():
    global unclean_stop
    if not INSTALLED:
        return
    try:
        started = os.path.getmtime(RUNNING_FLAG)
    except OSError:
        started = None
    if started is not None:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        boot_time = time.time() - kernel32.GetTickCount64() / 1000   # bilgisayarın açılış zamanı
        unclean_stop = "power_loss" if boot_time > started else "crashed"
        log.warning("log.unclean_stop_" + unclean_stop)
    try:
        with open(RUNNING_FLAG, "w", encoding="utf-8"):
            pass
    except OSError:
        pass


def report_unclean_stop():
    global unclean_stop
    if unclean_stop and machine is not None and tell_api("/machine/unexpected-stop", {"reason": unclean_stop}):
        unclean_stop = None


class BackupService(win32serviceutil.ServiceFramework):
    # Windows'ta Hizmetler (services.msc) ekranında görünen ad ve açıklama
    _svc_name_ = "superbackup-service"
    _svc_display_name_ = "SuperBackup Service"
    _svc_description_ = ("Backs up folders on this computer to the destinations (local disk, pCloud, Google Drive) "
                         "set in the company's SuperBackup panel. Backups run on the schedule set in the panel.")

    def __init__(self, args):
        super().__init__(args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)

    shutting_down = False   # bilgisayar kapanıyor (SvcShutdown): durdurma "elle" sayılmaz
    shutdown_notice = None  # "bilgisayar kapanıyor" haberini gönderen thread (servis kapanmadan biter)

    def SvcShutdown(self):
        # Bu fonksiyon tanımlı olunca Windows kapanırken servise ayrıca haber verir (normal durdurmadan ayrılsın)
        self.shutting_down = True
        # Panelde "Shut down" yazsın. Windows kapanırken servislere birkaç saniye verir: haber, işlerin durmasını
        # beklemeden hemen ayrı thread'de gider
        self.shutdown_notice = threading.Thread(target=tell_api, args=("/machine/shutdown",), daemon=True)
        self.shutdown_notice.start()
        self.SvcStop()

    def SvcStop(self):
        log.info("log.service_stopping")
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        stopping.set()
        win32event.SetEvent(self.stop_event)

    def SvcDoRun(self):
        global last_api_check, last_status_report, last_checkpoint
        # Önce veri klasörü: sadece SYSTEM; kaldırıcı not bıraktıysa veriler silinir ve servis başlamaz
        lock_data_dir()
        if uninstalling():
            return
        for flag in (UPDATE_FLAG, PANEL_REMOVAL_FLAG):   # güncelleme bitti; yarım kalmış panel kaldırması notu
            try:
                os.remove(flag)
            except OSError:
                pass
        take_handoff()       # kurulumun bıraktıkları (sunucunun adresi, kod); eski token dosyaları silinir
        seal_files()         # şifresiz gelenler şifrelenir
        load_api_url()
        reload_config()   # önce ayarları oku: loglar doğru klasöre gitsin
        log.info("log.service_started")
        check_previous_run()   # önceki çalışma düzgün bitti mi (zorla öldürme, çökme, elektrik kesintisi)?
        if INSTALLED:
            threading.Thread(target=pipe_server, daemon=True).start()   # tepsi ikonunun istekleri (About, Remove)
            threading.Thread(target=tray_keeper, daemon=True).start()   # güncellemeden sonra tepsiyi geri aç
        load_state()
        load_run_keys()   # süren şifreli yedeklerin şifreleri ve sunucuya gitmemiş kilitli şifreler
        load_history()
        update_finished()   # önceki otomatik güncelleme bitti mi
        pool = ThreadPoolExecutor(WORKERS)
        threading.Thread(target=restore_loop, daemon=True).start()   # geri yükleme istekleri
        threading.Thread(target=update_loop, daemon=True).start()    # otomatik güncelleme
        threading.Thread(target=ws_listen, daemon=True).start()   # sunucudan anlık haber (zil)
        start_local_watch()   # yerel hedeflerde silinme izleme

        try:
            while True:
                # Belirli aralıklarla API'ye sor, işler değiştiyse config.json'ı güncelle
                # Zil çaldıysa hemen; yoksa WebSocket bağlıyken SAFETY_CHECK_SECONDS'ta, değilken API_CHECK_SECONDS'ta bir
                every = SAFETY_CHECK_SECONDS if ws_connected.is_set() else API_CHECK_SECONDS
                if jobs_changed.is_set() or time.time() - last_api_check >= every:
                    bell = jobs_changed.is_set()
                    jobs_changed.clear()
                    last_api_check = time.time()
                    if machine is None:
                        register_machine()   # ilk açılışta kurulum koduyla API'ye kaydol (kimlik yoksa)
                        if machine is not None:
                            publish_machine_id()
                    sync_from_api(sync=ws_connected.is_set() and not bell)   # zil yoksa sigorta: tek istekte hepsi

                reload_config()
                now = datetime.now()

                for job in ([] if updating.is_set() else jobs):   # güncelleme başlamak üzere: yeni yedek yok
                    key = (job["source"], job["target"])

                    # Bu işin dosyaları hâlâ kopyalanıyorsa tekrar başlatma
                    with running_lock:
                        if key in running:
                            continue

                    try:
                        # Ne yapılacak: normal çalışma mı, yeniden deneme mi, hiçbiri mi?
                        action = None
                        with running_lock:
                            unf = unfinished.get(key)
                            retry = retries.get(key)
                        if is_due(job, key, now):
                            action = "run"
                        elif unf:
                            # Servis yedek sürerken durmuş: kısa kesintide kaldığı yerden devam, uzun kesintide yeni yedek
                            started = datetime.fromisoformat(unf["started"])
                            action = "resume" if now - started <= RESUME_WINDOW else "run"
                        elif retry and not retry.get("started") and time.time() >= retry["at"]:
                            action = "retry"
                        if action is None:
                            continue

                        # İzin kontrolü: sorun varsa iş bekler, ACCESS_RECHECK saniyede bir tekrar bakılır
                        problem = access_problems.get(key)
                        if problem and time.time() < problem["next_check"]:
                            continue

                        error = check_access(job)
                        if error:
                            if not problem or problem["error"] != error:
                                log.error("log.access_problem", source=job["source"], target=job["target"], error=error)
                            with running_lock:
                                access_problems[key] = {"error": error, "next_check": time.time() + ACCESS_RECHECK}
                            continue

                        if problem:
                            log.info("log.access_restored", source=job["source"], target=job["target"])
                            with running_lock:
                                del access_problems[key]

                        if action in ("run", "resume"):
                            if local_watcher and job.get("target_type") == "local":
                                local_watcher.check_now(job["target"])   # ağ klasöründe yedekten önce tam karşılaştırma
                            if action == "run":
                                # Normal çalışma bekleyen yeniden denemenin ve yarım kalan çalışmanın yerini alır
                                with running_lock:
                                    retries.pop(key, None)
                                    abandoned = unfinished.pop(key, None)
                                if abandoned:
                                    give_up_unfinished(job, key, abandoned)
                                folder = now.strftime(FOLDER_FORMAT)   # bu çalışmanın hedefteki tarih klasörü
                                with running_lock:
                                    last_runs[key] = now
                                    last_schedules[key] = job["schedule"]
                                    # Bitene kadar "yarım": servis bu sırada durursa açılınca kaldığı yerden devam eder
                                    unfinished[key] = {"folder": folder, "started": now.isoformat(timespec="seconds"),
                                                       "total": None}
                                save_state()
                                log.info("log.job_started", backup_type=job.get("backup_type", "full"),
                                         source=job["source"], target=job["target"])
                            else:
                                with running_lock:
                                    folder = unf["folder"]
                                clean_temp(job, folder)   # ani kesintide yarım kalan geçici dosyalar
                                recycle_clean_temp(job, folder)
                            recycle_free_space(job)   # geri dönüşüm: diskte yer azsa en eski dosyaları sil (yedeğin başında)
                            paths = list_files(job["source"])
                            listed = list(paths)   # kaynaktaki bütün dosyalar (katalog: kaynağın bu andaki hali)
                            verify = {}
                            if job.get("backup_type", "full") == "incremental" or is_flat(job):
                                # Her dosya için tek soru: tam bu hali daha önce yedeklendi mi? (kayıttan; yedeklendiyse hangi klasörde)
                                # Tarihsiz işte Full da böyle: değişmeyen dosyanın tek kopyası zaten hedefte
                                done = {}
                                for p in paths:
                                    record = already_backed_up(job, key, p)
                                    if record:
                                        done[p] = record
                                if job.get("mode", "copy") == "move":
                                    # Taşı: yedeklenmiş olanlar kopyalanmaz; o klasördeki kopya doğrulanıp kaynaktan silinir
                                    verify = done
                                    log.info("log.incremental_verify", done=len(done), total=len(paths))
                                else:
                                    # Kopyala: yedeklenmiş olanlar atlanır
                                    log.info("log.incremental_new", new=len(paths) - len(done), total=len(paths))
                                    paths = [p for p in paths if p not in done]
                            already = 0
                            if action == "resume":
                                # Kesintiden önce bu çalışmanın klasörüne yedeklenmiş ve o zamandan beri değişmemiş dosyalar
                                # tekrar kopyalanmaz. Taşı'da kaynaktan silinmemiş olabilirler: doğrulanıp silinirler.
                                with running_lock:
                                    records = {p: list(r) for p, r in backed_up.get(key, {}).items()
                                               if len(r) >= 3 and r[2] == folder}
                                    already = len(records)
                                here = {}
                                for p in paths:
                                    record = records.get(p)
                                    try:
                                        if record and record[:2] == [os.stat(lp(p)).st_size, os.stat(lp(p)).st_mtime_ns]:
                                            here[p] = record
                                    except OSError:
                                        pass
                                if job.get("mode", "copy") == "move":
                                    verify.update(here)
                                    # Kesintiden önce taşınanlar kaynakta yok ama bu yedeğin parçası: katalogda (Geri yükle) görünsünler
                                    known = set(listed)
                                    listed += [p for p in records if p not in known]
                                    already -= len(here)   # bunlar bu turda doğrulanıp sayılacak
                                else:
                                    paths = [p for p in paths if p not in here]
                                with running_lock:
                                    total = (unfinished.get(key) or {}).get("total")
                                log.info("log.backup_resumed", left=len(paths), total=total or already + len(paths),
                                         folder=folder, source=job["source"], target=job["target"])
                            if not paths:
                                log.info("log.job_nothing_to_copy", source=job["source"], target=job["target"])
                                with running_lock:
                                    # Kopyalanacak dosya yok: çalışma yine de başarılı; panelde son sonuç olarak görünür
                                    last_results[key] = {"finished": now_text(), "files": already, "failed": 0}
                                    unfinished.pop(key, None)
                                record_catalog(job, key, folder, listed, True)   # kopyalanacak yok ama silinen olabilir
                                save_state()
                                continue
                            if action == "run":
                                with running_lock:
                                    if key in unfinished:
                                        unfinished[key]["total"] = len(paths)   # "yarım kaldı: 360 / 2000" için
                                save_state()
                            if len(paths) > len(verify):   # klasör sadece en az bir dosya kopyalanacaksa oluşur
                                log.info("log.job_folder", folder=folder)
                            start_job(pool, job, key, paths, get_retry(job)["count"], folder, verify, listed, already)

                        else:
                            # Sadece hatalı dosyaları tekrar kopyala. Kayıt, deneme bitene kadar
                            # state.json'da kalır; servis bu sırada yeniden başlarsa deneme tekrar yapılır
                            with running_lock:
                                retry = retries[key]
                                retry["started"] = True
                            log.info("log.job_retrying", count=len(retry["paths"]), source=job["source"], target=job["target"])
                            clean_temp(job, retry.get("folder"))
                            start_job(pool, job, key, retry["paths"], retry["left"],
                                      retry.get("folder") or now.strftime(FOLDER_FORMAT))

                    except Exception:
                        log.exception("log.job_error", source=job["source"], target=job["target"])
                        continue

                status = build_status()
                write_status(status)
                # Belirli aralıklarla durumu API'ye gönder (panelde sonuçlar ve ilerleme). WebSocket bağlıyken sadece
                # değiştiyse gider (en fazla STATUS_REPORT_SECONDS'ta bir); bağlı değilken her seferinde normal istekle.
                if time.time() - last_status_report >= STATUS_REPORT_SECONDS:
                    last_status_report = time.time()
                    if remove_check.is_set():
                        remove_check.clear()
                        report_status(status)   # zil: kaldırıldı mı? normal isteğin cevabındaki "remove" söyler
                    elif not send_status_ws(status):
                        report_status(status)   # WebSocket bağlı değil: eskisi gibi normal istekle
                    report_logs()
                    send_run_keys()          # şifreli yedeklerin kilitli şifreleri (gitmeyen kaldıysa)
                    send_catalog()           # yedeklerde kaynakta ne değişti (Geri yükle: "o tarihteki hali")
                    check_forced_removal()   # servis zorla siliniyor mu (sc delete)?
                    report_unclean_stop()    # önceki çalışma düzgün bitmediyse (bildirilmediyse)
                write_history()
                # Yedek sürerken yedeklenen dosyaları diske yaz: ani kesintide (elektrik, çökme) devam ederken tekrar
                # kopyalanmasınlar (en fazla son dakikanınkiler tekrar kopyalanır)
                if running and time.time() - last_checkpoint >= CHECKPOINT_SECONDS:
                    last_checkpoint = time.time()
                    save_state()

                if win32event.WaitForSingleObject(self.stop_event, 1000) == win32event.WAIT_OBJECT_0:
                    break
        except Exception:
            log.exception("log.service_crashed")
            raise
        finally:
            # Çalışan thread'lere dur de, sırada bekleyenleri hiç başlatma, bitmelerini bekle
            stopping.set()
            pool.shutdown(wait=True, cancel_futures=True)
            save_state()   # bu çalışmada yedeklenenler: açılınca yarım kalan yedek bunları tekrar kopyalamaz
            write_status(build_status())
            write_history()

        log.info("log.service_stopped")
        if not uninstalling():   # kaldırıcı servisi durdurduysa: haber verilir, veriler silinir
            check_forced_removal()   # durdurulmadan hemen önce "sc delete" denmiş olabilir
            if forced_removal_reported:
                wipe_data()   # zorla silindi: veriler hemen silinir (program dosyalarını kaldırıcı siler)
                return
            try:
                os.remove(RUNNING_FLAG)   # düzgün kapandı
            except OSError:
                pass
            # Biri servisi durdurdu (bilgisayar kapanırken ve güncellemede değil): panelde "servis durduruldu"
            if not self.shutting_down and not os.path.exists(UPDATE_FLAG) and not removal_started:
                tell_api("/machine/stopped")
            if self.shutdown_notice is not None:
                self.shutdown_notice.join(5)   # "bilgisayar kapanıyor" haberi gitmeden servis kapanmasın


if __name__ == "__main__":
    if len(sys.argv) == 1 and INSTALLED:
        # Windows servisi başlatıyor (exe argümansız çalıştırıldı): servisi Windows'un servis yöneticisine bağla
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(BackupService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        # Komut satırı (geliştirirken): install / start / stop / remove ... Kurulum dosyası servisi Windows'un kendi
        # aracıyla (sc.exe) kaydeder; derlenmiş programda bu komutlar servisi yanlış yola kaydedebilir.
        win32serviceutil.HandleCommandLine(BackupService)
