import hashlib
import importlib
import json
import logging
import os
import platform
import re
import secrets
import shutil
import socket
import ssl
import stat
import sys
import tempfile
import threading
import subprocess
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import servicemanager
import win32event
import win32service
import win32serviceutil

# Servisin klasörleri:
# - BASE_DIR: programın kendisi (kurulumda C:\Program Files\SuperBackup; derlenmiş exe'nin klasörü)
# - DATA_DIR: makineye özel bütün veriler (kimlik, ayarlar, durum, loglar): C:\ProgramData\SuperBackup.
#   Bu klasöre sadece SYSTEM girebilir (servis her açılışta izinleri böyle ayarlar); kullanıcılar ve normal
#   yöneticiler açamaz. İçindeki JSON dosyaları Windows'un DPAPI şifrelemesiyle şifreli: sadece SYSTEM hesabı
#   (yani bu servis) çözebilir.
# Geliştirirken (python service.py) ikisi de service.py'nin klasörü ve dosyalar şifresiz.
COMPILED = "__compiled__" in globals() or getattr(sys, "frozen", False)   # Nuitka (ya da PyInstaller) ile derlenmiş mi
if COMPILED:
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    DATA_DIR = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "SuperBackup")
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    DATA_DIR = BASE_DIR
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
VERSION = "1.0.0"   # servisin sürümü (kurulumda sunucuya gider; panelde, e-postada ve tepsideki About'ta görünür)
MACHINE_PATH = os.path.join(DATA_DIR, "machine.json")   # API'nin verdiği kimlik: id + gizli anahtar
ENROLL_PATH = os.path.join(DATA_DIR, "enroll.json")   # kurulum kodu: {"code"}; kayıttan sonra silinir
# Kurulumun bıraktığı dosya: {"api_url", "code"}. Servis açılınca DATA_DIR'e (şifreli) taşır ve siler.
# Kurulum DATA_DIR'e yazamaz (sadece SYSTEM girebilir), o yüzden bu yol.
SETUP_PATH = os.path.join(BASE_DIR, "setup.json")
# Kurulumun okuyabildiği tek bilgi (gizli değil): makine hâlâ bir hesapta mı? Güncellemede kod sorulup
# sorulmayacağına kurulum buna bakarak karar verir: {"in_account": true}
LINKED_PATH = os.path.join(BASE_DIR, "linked.json")

# targets/ paketi programın içinde (derlenmiş); geliştirirken service.py'nin yanında
sys.path.insert(0, BASE_DIR)
STATE_PATH = os.path.join(DATA_DIR, "state.json")
STATUS_PATH = os.path.join(DATA_DIR, "status.json")
HISTORY_PATH = os.path.join(DATA_DIR, "history.json")
TEMP_SUFFIX = ".bksvc.part"   # servisin geçici dosyalarının uzantısı; taramada atlanır
WORKERS = 4
CHUNK_SIZE = 1024 * 1024   # 1 MB
DEFAULT_RETRY = {"count": 3, "delay": 60}   # 3 kez, 60 saniye arayla
ACCESS_RECHECK = 60   # kaynak/hedef izin sorunu varsa kaç saniyede bir tekrar bakılacak
# API'nin adresi DATA_DIR'deki server.json'da: {"api_url": "https://..."} (servis açılırken okunur; SvcDoRun)
SERVER_PATH = os.path.join(DATA_DIR, "server.json")
API_URL = None
API_CHECK_SECONDS = 30                    # API'ye kaç saniyede bir sorulacak
STATUS_REPORT_SECONDS = 5                 # durum (sonuçlar ve ilerleme) ve yeni loglar API'ye kaç saniyede bir gönderilecek
PENDING_LOGS_MAX = 5000                   # API'ye gönderilmeyi bekleyen en fazla log satırı
# API'ye HTTPS ile bağlanırken bilgisayarın güvendiği sertifika otoritelerini kullan (sunucuda Let's Encrypt)
API_SSL = ssl.create_default_context()
LOG_NAME_RE = re.compile(r"^log_(\d{4}-\d{2}-\d{2})\.jsonl$")

# config.json'daki "settings" bölümünde yazılmayan ayarlar için varsayılanlar
DEFAULT_SETTINGS = {
    "log_dir": "logs",            # log klasörü (göreli ise DATA_DIR'in içinde: sadece SYSTEM okuyabilir)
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
            self.stream.write(self.format(record) + "\n")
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
    if isinstance(error, OSError) and error.errno:
        return {"code": "error.os", "params": {"errno": error.errno, "path": error.filename, "text": str(error)}}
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


apply_log_settings()   # config okunana kadar varsayılan ayarlarla logla

# Log satırları dosyaya yazılırken bir kopyası da API'ye gönderilmek üzere biriktirilir
api_log_handler = ApiLogHandler()
api_log_handler.setFormatter(JsonFormatter())
_logger.addHandler(api_log_handler)

DAYS = ["pzt", "sal", "car", "per", "cum", "cmt", "paz"]
SCHEDULE_TYPES = ["daily", "weekly", "interval"]
MODES = ["copy", "move"]
COMPRESSIONS = ["none", "zip"]   # none: dosyalar olduğu gibi; zip: zip olmayan her dosya ayrı ayrı ziplenir   # copy: kaynak kalır; move: dosya hedefte doğrulandıktan sonra kaynaktan silinir
BACKUP_TYPES = ["full", "incremental"]   # full: her çalışmada bütün dosyalar; incremental: daha önce yedeklenmemiş (yeni/değişmiş) dosyalar
FOLDER_FORMAT = "%Y-%m-%d_%H-%M-%S"   # her çalışma hedefte bu adla bir klasöre yazılır, örn. 2026-11-23_02-00-00
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")   # HH:MM, örn. 03:00

jobs = []            # config'teki geçerli işler
config_mtime = None  # config'in en son okunduğu andaki değiştirilme zamanı
config_errors = []   # config'teki hatalı kayıtlar (status.json'da gösterilir)

last_runs = {}   # (source, target) -> işin son çalıştığı zaman
last_schedules = {}   # (source, target) -> iş son çalıştığında zamanlaması neydi

running = {}                      # (source, target) -> {"pending", "failed_paths", "retries_left"}
retries = {}                      # (source, target) -> {"paths", "at", "left"}: bekleyen yeniden denemeler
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
last_api_check = 0                # API'ye en son ne zaman soruldu
last_status_report = 0            # durum API'ye en son ne zaman gönderildi
last_results = {}                 # (source, target) -> işin son çalışmasının sonucu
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
        data=json.dumps({"code": code, "hostname": socket.gethostname(), "system": system_name(),
                         "version": VERSION}).encode("utf-8"),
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
    write_linked(True)
    register_error = False
    log.info("log.enrolled", name=answer["name"])


def sync_from_api():
    """API'deki işleri alır; config.json'dakilerden farklıysa config.json'ı günceller.
    config.json değişince reload_config() yeni işleri kendisi okur."""
    global api_error
    if machine is None:
        return   # henüz kimlik yok (API'ye kaydolunamadı): register_machine() tekrar deneyecek

    # Sadece bu makinenin işlerini iste: API makineyi kimlik başlıklarından tanır
    request = urllib.request.Request(API_URL + "/jobs", headers=machine_headers())
    try:
        with urllib.request.urlopen(request, timeout=5, context=API_SSL) as response:
            api_jobs = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 401:
            write_linked(False)   # kurulum tekrar çalıştırılırsa kod sorsun
        if not api_error:
            if error.code == 401:
                # Sunucu bu kimliği tanımıyor (makine silinmiş ya da sunucunun veritabanı sıfırlanmış):
                # panelden yeni kurulum kodu alıp kurulum yeniden çalıştırılmalı. O zamana kadar mevcut işlerle devam.
                log.error("log.machine_unknown")
            else:
                log.error("log.api_unreachable", error=error_info(error))
            api_error = True
        return
    except (OSError, ValueError) as error:
        if not api_error:
            log.error("log.api_unreachable", error=error_info(error))
            api_error = True
        return

    if api_error:
        log.info("log.api_reachable")
        api_error = False
    if not os.path.exists(LINKED_PATH):
        write_linked(True)

    try:
        config = read_config()
    except (OSError, ValueError):
        config = {}
    if not isinstance(config, dict):
        config = {}

    if config.get("jobs") == api_jobs:
        return   # değişiklik yok

    config["jobs"] = api_jobs   # sadece işler değişir, settings olduğu gibi kalır
    write_json(CONFIG_PATH, config)
    log.info("log.jobs_updated", count=len(api_jobs))


def read_config():
    return read_json(CONFIG_PATH)


def now_text():
    return datetime.now().isoformat(timespec="seconds")


# ---------------- Şifreli dosyalar (İş 3) ----------------
# DATA_DIR'deki JSON dosyaları DPAPI ile şifrelenir (Windows'un kendi şifrelemesi; anahtarı Windows saklar).
# Servis SYSTEM hesabıyla çalıştığı için dosyaları sadece SYSTEM çözebilir: dosya kopyalansa bile başka bir
# hesapta ya da başka bir bilgisayarda açılamaz. Eski (şifresiz) dosyalar da okunur, ilk yazışta şifrelenir.
ENCRYPTED_MAGIC = b"SBDPAPI1"


def protect(raw):
    if not COMPILED:
        return raw   # geliştirirken şifresiz
    import win32crypt
    return ENCRYPTED_MAGIC + win32crypt.CryptProtectData(raw, "SuperBackup", None, None, None, 0x1)


def unprotect(blob):
    if not blob.startswith(ENCRYPTED_MAGIC):
        return blob   # eski, şifresiz dosya
    import win32crypt
    return win32crypt.CryptUnprotectData(blob[len(ENCRYPTED_MAGIC):], None, None, None, 0x1)[1]


def read_json(path):
    with open(path, "rb") as f:
        return json.loads(unprotect(f.read()).decode("utf-8"))


def write_json(path, data):
    """Şifreleyip önce geçici dosyaya yazar, sonra tek adımda yerine koyar; yarım dosya oluşmaz."""
    raw = json.dumps(data, ensure_ascii=False, indent=4).encode("utf-8")
    temp_path = path + ".tmp"
    with open(temp_path, "wb") as f:
        f.write(protect(raw))
    os.replace(temp_path, path)


def secure_data_dir():
    """DATA_DIR'i oluşturur ve izinlerini ayarlar: sadece SYSTEM (sahibi de SYSTEM). İçindekiler bu izni miras alır."""
    os.makedirs(DATA_DIR, exist_ok=True)
    if not COMPILED:
        return
    import ntsecuritycon
    import win32security
    system = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid)
    dacl = win32security.ACL()
    dacl.AddAccessAllowedAceEx(win32security.ACL_REVISION,
                               ntsecuritycon.OBJECT_INHERIT_ACE | ntsecuritycon.CONTAINER_INHERIT_ACE,
                               ntsecuritycon.FILE_ALL_ACCESS, system)
    win32security.SetNamedSecurityInfo(
        DATA_DIR, win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION
        | win32security.OWNER_SECURITY_INFORMATION, system, None, dacl, None)


def take_setup():
    """Kurulumun bıraktığı setup.json'u DATA_DIR'e (şifreli) taşır: sunucunun adresi ve varsa kurulum kodu.
    Kod varsa makine bu kodla yeni kimlik alacak: eski kimlik silinir. Eski sürümden (veriler Program Files'ta,
    şifresiz) kalan dosyalar da buraya taşınır."""
    for name in ("server.json", "machine.json", "config.json", "state.json", "history.json"):
        old = os.path.join(BASE_DIR, name)
        if BASE_DIR != DATA_DIR and os.path.exists(old):
            try:
                if not os.path.exists(os.path.join(DATA_DIR, name)):
                    write_json(os.path.join(DATA_DIR, name), read_json(old))
                os.remove(old)
            except (OSError, ValueError):
                pass
    if BASE_DIR != DATA_DIR:
        shutil.rmtree(os.path.join(BASE_DIR, "logs"), ignore_errors=True)
        for name in ("status.json", "enroll.json", "machine.json.old", "running.flag"):
            try:
                os.remove(os.path.join(BASE_DIR, name))
            except OSError:
                pass
    try:
        setup = read_json(SETUP_PATH)
    except (OSError, ValueError):
        return
    if setup.get("api_url"):
        write_json(SERVER_PATH, {"api_url": setup["api_url"]})
    if setup.get("code"):
        for path in (MACHINE_PATH, ENROLL_PATH):
            try:
                os.remove(path)
            except OSError:
                pass
        write_json(ENROLL_PATH, {"code": setup["code"]})
    os.remove(SETUP_PATH)


def write_linked(in_account):
    """Kurulumun okuyacağı (gizli olmayan) bilgi: makine hâlâ bir hesapta mı"""
    try:
        with open(LINKED_PATH, "w", encoding="utf-8") as f:
            f.write('{"in_account":%s}' % ("true" if in_account else "false"))
    except OSError:
        pass


def state_key(key):
    # JSON'da anahtar metin olmak zorunda: ("C:\\A", "D:\\A") -> "C:\\A|D:\\A"
    return key[0] + "|" + key[1]


def load_state():
    """Servis açılırken son çalışma zamanlarını ve bekleyen yeniden denemeleri state.json'dan okur."""
    try:
        data = read_json(STATE_PATH)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as error:
        log.error("log.state_unreadable", error=error_info(error))
        return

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


def save_state():
    """Son çalışma zamanlarını ve bekleyen yeniden denemeleri state.json'a yazar."""
    with running_lock:
        data = {}
        for key in set(last_runs) | set(retries) | set(backed_up):
            last_run = last_runs.get(key)
            retry = retries.get(key)
            data[state_key(key)] = {
                "last_run": last_run.isoformat(timespec="seconds") if last_run else None,
                "schedule": last_schedules.get(key),
                "files": backed_up.get(key),
                "retry": {
                    "paths": list(retry["paths"]),
                    "at": datetime.fromtimestamp(retry["at"]).isoformat(timespec="seconds"),
                    "left": retry["left"],
                    "folder": retry.get("folder")
                } if retry else None
            }

    with state_lock:
        try:
            write_json(STATE_PATH, data)
        except OSError as error:
            log.error("log.state_unwritable", error=error_info(error))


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
    log.info("log.config_loaded", valid=len(valid_jobs), skipped=len(data["jobs"]) - len(valid_jobs))


def get_retry(job):
    # Config'te yazılmayan değerler için varsayılanı kullan
    return {**DEFAULT_RETRY, **job.get("retry", {})}


def calculate_hash(path):
    sha256 = hashlib.sha256()
    with open(lp(path), "rb") as f:
        while True:
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            sha256.update(chunk)
    return sha256.hexdigest()


def needs_zip(job, path):
    """İş zip'li ise ve dosya zaten .zip değilse True."""
    return job.get("compression", "none") == "zip" and not path.lower().endswith(".zip")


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


def zip_content_hash(zip_path):
    """Zip'in içindeki tek dosyayı açıp okur, SHA-256'sını döndürür (doğrulama için)."""
    sha256 = hashlib.sha256()
    with ZipFile(lp(zip_path)) as zf, zf.open(zf.namelist()[0]) as f:
        while True:
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            sha256.update(chunk)
    return sha256.hexdigest()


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


def check_access(job):
    """İş için gereken izinler varsa None, yoksa sorunu ({"code", "params"}) döndürür."""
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


# ---------------- Bulut hesaplarının erişimi (İş 3) ----------------
# pCloud / Google Drive token'ları makinede hiçbir dosyada durmaz: iş yedek alacağı zaman sunucudan istenir
# (/machine/cloud-token/<bulut hesabı>) ve sadece hafızada tutulur. Drive'ın anahtarı 1 saatliktir;
# süresi dolmadan yenisi istenir.
CLOUD_TOKENS = {}                  # bulut hesabı id -> (token, son geçerlilik zamanı); sadece hafızada
cloud_lock = threading.Lock()


def cloud_token(job, fresh=False):
    """İşin bulut hesabının erişimi: pCloud {"kind", "api", "access_token"}; Drive {"kind", "access_token", "expires_in"}"""
    cloud_id = job.get("cloud_account_id")
    if not cloud_id or machine is None:
        raise ServiceError("target.cloud_account_missing")
    with cloud_lock:
        cached = CLOUD_TOKENS.get(cloud_id)
        if cached and not fresh and cached[1] > time.time() + 300:
            return cached[0]
    request = urllib.request.Request(API_URL + "/machine/cloud-token/%d" % int(cloud_id), headers=machine_headers())
    try:
        with urllib.request.urlopen(request, timeout=15, context=API_SSL) as response:
            token = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 409:
            raise ServiceError("target.cloud_token_invalid")
        raise ServiceError("target.cloud_token_failed", status=error.code)
    except (OSError, ValueError) as error:
        raise ServiceError("target.cloud_token_failed", status=str(error))
    with cloud_lock:
        CLOUD_TOKENS[cloud_id] = (token, time.time() + int(token.get("expires_in", 86400)))
    return token


def available_target_types():
    """Hedef türleri: targets/__init__.py'deki liste (her tür kendi klasöründe, aynı adlı dosyasıyla:
    targets/local/local.py -> "local" ...). Program derlendiği için klasöre bakılmaz, türler programın içinde."""
    import targets
    return sorted(targets.TYPES)


def target_module(target_type):
    """Hedef türünün dosyasını yükler: "pcloud" -> targets/pcloud/pcloud.py"""
    return importlib.import_module("targets.%s.%s" % (target_type, target_type))


_helpers = None


def helpers():
    """Hedef dosyalarının kullandığı ortak yardımcılar (hedef dosyaları servisin geri kalanını bilmez)."""
    global _helpers
    if _helpers is None:
        _helpers = SimpleNamespace(
            BASE_DIR=BASE_DIR, CHUNK_SIZE=CHUNK_SIZE, TEMP_SUFFIX=TEMP_SUFFIX, stopping=stopping,
            lp=lp, norm_path=norm_path, calculate_hash=calculate_hash, clear_readonly=clear_readonly,
            reserve_space=reserve_space, release_space=release_space, list_files=list_files,
            ServiceError=ServiceError, err=err, error_info=error_info, cloud_token=cloud_token)
    return _helpers


def get_target(job):
    """İşin hedefi: config'teki target_type'a göre targets/ klasöründeki dosyadan."""
    return target_module(job["target_type"]).Target(job, helpers())


def backup_rel_path(job, path, folder, zipped):
    """Dosyanın hedefin içindeki yolu: "<tarih klasörü>/alt/a.txt" (zip'li saklandıysa a.txt.zip)."""
    rel = folder + "/" + os.path.relpath(path, job["source"]).replace(os.sep, "/")
    return rel + ".zip" if zipped else rel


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
    try:
        if zipped:
            # Önce bu bilgisayarın geçici klasöründe zip'le ve zip'i doğrula; hedefe zip konur
            temp_zip = os.path.join(tempfile.gettempdir(), "bksvc-" + secrets.token_hex(4) + ".zip" + TEMP_SUFFIX)
            info["status"] = "zipping"
            source_sha256 = zip_one(path, temp_zip, info)
            if source_sha256 != zip_content_hash(temp_zip):
                raise ServiceError("error.zip_verify_failed", path=path)
            os.utime(lp(temp_zip), ns=(source_info.st_atime_ns, source_info.st_mtime_ns))   # zip'in tarihi = kaynağın tarihi
            upload_path = temp_zip

        info["copied"] = 0
        file_sha256, stored_hash = target.save(upload_path, rel, info)
        if not zipped:
            source_sha256 = file_sha256
    finally:
        # Geçici zip'i her durumda sil
        if temp_zip and os.path.exists(lp(temp_zip)):
            os.remove(lp(temp_zip))

    # Kaynak yedekleme sırasında değiştiyse kopya karışık olabilir: hata say, yeniden deneme kuralı tekrar dener
    after = os.stat(lp(path))
    if (after.st_size, after.st_mtime_ns) != (source_info.st_size, source_info.st_mtime_ns):
        raise ServiceError("error.file_changed", path=path)

    log.info("log.zipped" if zipped else "log.saved", path=path, target=info["target"])
    return zipped, source_sha256, stored_hash


def list_files(source):
    paths = []
    for folder, _, files in os.walk(lp(source)):
        for name in files:
            if name.endswith(TEMP_SUFFIX):
                continue   # yarım kalmış geçici dosya: yedekleme
            # Önekli yolu loglarda ve hesaplarda normal haliyle kullan
            paths.append(unlp(os.path.join(folder, name)))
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


def start_job(pool, job, key, paths, retries_left, folder, verify=None):
    """folder: bu çalışmanın tarih klasörü. verify: Taşı + incremental'da önce doğrulanacak dosyalar {dosya: kaydı}."""
    verify = verify or {}
    with running_lock:
        running[key] = {"pending": len(paths), "total": len(paths), "failed_paths": [], "retries_left": retries_left,
                        "folder": folder}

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
        with running_lock:
            backed_up.setdefault(key, {})[path] = [source_info.st_size, source_info.st_mtime_ns, saved_folder,
                                                   zipped, source_sha256, stored_hash]

        # Taşıma: dosya hedefte doğrulandı, şimdi kaynaktan sil
        if job.get("mode", "copy") == "move":
            clear_readonly(path)   # salt okunur dosya Windows'ta silinemez
            os.remove(lp(path))
            log.info("log.source_deleted", path=path)
        info["status"] = "done"
    except InterruptedError:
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
            done = state["pending"] == 0

            if done:
                del running[key]
                # Panelde gösterilecek sonuç: ne zaman bitti, kaç dosyadan kaçı hatalı
                last_results[key] = {
                    "finished": now_text(),
                    "files": state["total"],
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
            save_state()   # yeni yeniden deneme (ya da silinen kayıt) servis yeniden başlasa da kaybolmasın
            failed_count = len(state["failed_paths"])
            if failed_count == 0:
                log.info("log.job_done", source=job["source"], target=job["target"])
            elif retry:
                total = get_retry(job)["count"]
                log.warning("log.job_retry_scheduled", failed=failed_count, source=job["source"], target=job["target"],
                            attempt=total - retry["left"], total=total, delay=get_retry(job)["delay"])
            else:
                log.error("log.job_failed", failed=failed_count, source=job["source"], target=job["target"])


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
            job_list.append(entry)

        data = {
            "updated": now_text(),
            "os": platform.system(),   # "Windows" / "Linux": panelde makinenin yanında görünür
            "config_errors": list(config_errors),
            "jobs": job_list,
            "active": [dict(info) for info in active.values()]
        }
    return data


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
            if r["kind"] == "list":
                files = target.list()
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


def restore_loop():
    """Ayrı thread: 5 saniyede bir geri yükleme isteklerine bakar (yedeklemeyi bekletmesin diye)."""
    while not stopping.wait(STATUS_REPORT_SECONDS):
        handle_restores()


def report_status(data):
    """Durumu API'ye gönderir; panel buradan okur.
    Cevapta "remove": true varsa panelden kaldır denmiştir: servis kendini kaldırır."""
    global last_contact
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
    last_contact = now_text()
    if answer.get("remove"):
        report_logs()   # kaldırılmadan önceki son loglar da panele gitsin
        remove_from_panel()


# ---------------- Kaldırma ve tepsi ikonu ----------------
# Servis makineden üç yolla kaldırılır, sonuç aynı: Inno Setup'ın kaldırıcısı (unins000.exe) servisi durdurur,
# Windows'tan kaydını siler, tepsi ikonunu kapatır ve C:\Program Files\SuperBackup klasörünü tamamen siler.
# - Panelden (çöp kutusu): durum gönderilirken cevapta "remove": true gelir -> remove_from_panel()
# - Tepsi ikonu › Remove: tepsi programı kodu bu servise yollar (named pipe) -> remove_with_code(kod, "tray")
# - Ayarlar › Uygulamalar › Uninstall: kaldırıcı kodu kendisi sorar ve sunucuya kendisi sorar (setup betiğinde)
# Önce sunucuya haber verilir (loga, olaylara ve hesabın e-postasına düşer), sonra kaldırıcı çalışır.
# Servis SYSTEM hesabıyla çalıştığı için tepsiden kaldırmada yönetici izni sorulmaz: yetki kaldırma kodunun kendisi.
PIPE_NAME = r"\\.\pipe\superbackup"   # tepsi programı servise buradan sorar (About bilgileri, Remove)
removing = False                      # kaldırma başladı mı? (iki kere başlamasın)
last_contact = None                   # sunucuyla en son ne zaman konuşuldu (About penceresinde görünür)
info_cache = {"at": 0, "data": None}  # sunucudan alınan makine bilgisi (ad, hesap, kurulma zamanı); 60 saniye saklanır


def api_call(path, body=None, timeout=10):
    """Servisin kimliğiyle API'ye istek (body varsa POST, yoksa GET); (durum kodu, cevap, başlıklar) döndürür.
    Ağ hatasında OSError fırlatır."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(API_URL + path, data=data, headers=machine_headers(),
                                     method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=API_SSL) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}"), response.headers
    except urllib.error.HTTPError as error:
        try:
            answer = json.loads(error.read().decode("utf-8") or "{}")
        except ValueError:
            answer = {}
        return error.code, answer, error.headers


def start_uninstall(delay=0):
    """Inno Setup'ın kaldırıcısını sessizce başlatır (/REMOVED: sunucu zaten onayladı, kod sorma).
    Kaldırıcı bu servisi durdurur; ayrı bir süreç olarak çalışsın diye servisten bağımsız başlatılır."""
    global removing
    removing = True
    try:
        # Kaldırıcı bu dosyayı görünce kod sormaz (sunucu zaten onayladı). Program Files'a sadece SYSTEM ve
        # yöneticiler yazabildiği için başkası bu dosyayı koyup kodsuz kaldıramaz.
        with open(os.path.join(BASE_DIR, "removed.flag"), "w", encoding="utf-8") as f:
            f.write(now_text())
    except OSError:
        pass
    uninstallers = sorted(f for f in os.listdir(BASE_DIR) if f.lower().startswith("unins") and f.lower().endswith(".exe"))
    if not uninstallers:
        log.error("log.uninstaller_missing")
        return
    command = [os.path.join(BASE_DIR, uninstallers[-1]), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/REMOVED"]

    def run():
        time.sleep(delay)
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, close_fds=True)
        except OSError:
            subprocess.Popen(command, creationflags=flags, close_fds=True)

    threading.Thread(target=run, daemon=True).start()


def remove_from_panel():
    """Panelden kaldır dendi: sunucuya haber ver, sonra kendini kaldır.
    Sunucuya ulaşılamazsa bir sonraki durumda tekrar denenir."""
    if removing:
        return
    try:
        status, _, _ = api_call("/machine/remove", {"via": "panel"})
    except (OSError, ValueError):
        return
    if status == 200:
        log.info("log.removing_self")
        start_uninstall()


def remove_with_code(code, via, uninstall=True):
    """Tepsiden Remove: kod bu makinenin kaldırma koduysa sunucuya haber verir ve kaldırmayı başlatır.
    via "apps": Ayarlar › Uygulamalar › Uninstall'dan açılan pencere; kaldırıcı zaten çalışıyor (uninstall=False).
    Tepsiye cevap: {"ok": true} ya da {"error": "unreachable" | "blocked" | "invalid_code" | "setup_code" |
    "other_machine_code" | "rejected", "left": kalan deneme, "retry_after": saniye}.
    Makine artık hiçbir hesaba bağlı değilse (sunucu tanımıyor) kod gerekmeden kaldırılır."""
    if removing:
        return {"ok": True}

    def finish():
        global removing
        removing = True   # servis durunca verilerini (DATA_DIR) siler
        if uninstall:
            start_uninstall(2)
    if machine is None:
        finish()
        return {"ok": True, "unlinked": True}
    try:
        status, answer, headers = api_call("/machine/remove/check", {"code": code})
        if status == 401:
            finish()
            return {"ok": True, "unlinked": True}
        if status == 429:
            return {"error": "blocked", "retry_after": int(headers.get("Retry-After") or 600)}
        if status != 200:
            left = headers.get("X-Attempts-Left")
            return {"error": answer.get("detail") or "invalid_code", "left": int(left) if left else None}
        status, _, _ = api_call("/machine/remove", {"code": code, "via": via})
    except (OSError, ValueError):
        return {"error": "unreachable"}
    if status != 200:
        return {"error": "rejected"}
    finish()   # tepsi cevabı alıp "kaldırıldı" yazabilsin diye 2 saniye sonra
    return {"ok": True}


def about():
    """Tepsideki About penceresinin bilgileri."""
    if machine is not None and time.time() - info_cache["at"] > 60:
        try:
            status, answer, _ = api_call("/machine/info", timeout=5)
            if status == 200:
                info_cache["data"] = answer
                info_cache["at"] = time.time()
        except (OSError, ValueError):
            pass
    info = info_cache["data"] or {}
    return {"version": VERSION, "service": "removing" if removing else "running", "server": API_URL,
            "account": info.get("account"), "name": info.get("name") or socket.gethostname(),
            "installed": info.get("created_at"), "linked": machine is not None,
            "last_contact": last_contact}


def pipe_server():
    """Ayrı thread: tepsi programının isteklerini dinler. Her istek tek bir JSON: {"cmd": "about"} ya da
    {"cmd": "remove", "code": "...", "via": "tray" | "apps"}. Bilgisayara giriş yapmış her kullanıcı bağlanabilir."""
    import win32file
    import win32pipe
    import win32security
    security = win32security.SECURITY_ATTRIBUTES()
    # SY: SYSTEM, BA: yöneticiler (tam yetki); AU: giriş yapmış kullanıcılar (okuma + yazma)
    security.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGW;;;AU)", win32security.SDDL_REVISION_1)
    while not stopping.is_set():
        try:
            pipe = win32pipe.CreateNamedPipe(
                PIPE_NAME, win32pipe.PIPE_ACCESS_DUPLEX,
                win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_READMODE_MESSAGE | win32pipe.PIPE_WAIT,
                win32pipe.PIPE_UNLIMITED_INSTANCES, 65536, 65536, 0, security)
        except Exception:
            log.exception("log.pipe_failed")
            time.sleep(5)
            continue
        try:
            win32pipe.ConnectNamedPipe(pipe, None)
            _, data = win32file.ReadFile(pipe, 65536)
            request = json.loads(data.decode("utf-8"))
            if request.get("cmd") == "remove":
                apps = request.get("via") == "apps"   # Uygulamalar listesi: kaldırıcı zaten çalışıyor
                answer = remove_with_code(str(request.get("code") or ""), "apps" if apps else "tray", uninstall=not apps)
            else:
                answer = about()
            win32file.WriteFile(pipe, json.dumps(answer).encode("utf-8"))
            win32file.FlushFileBuffers(pipe)
        except Exception:
            pass   # tepsi bağlantıyı yarıda kesti: bir sonrakini bekle
        finally:
            try:
                win32pipe.DisconnectNamedPipe(pipe)
            except Exception:
                pass
            win32file.CloseHandle(pipe)


def system_name():
    """İşletim sisteminin adı (kurulumda sunucuya gider, e-postada görünür): örn. "Windows 11 Pro" """
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
            name = winreg.QueryValueEx(key, "ProductName")[0]
            build = int(winreg.QueryValueEx(key, "CurrentBuildNumber")[0])
        # Windows 11 kayıt defterinde hâlâ "Windows 10" yazar; 22000 ve sonrası Windows 11
        return name.replace("Windows 10", "Windows 11") if build >= 22000 else name
    except (OSError, ValueError):
        return platform.platform()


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


# ---------------- Bekçi (İş 2) ----------------
# Servis kendi durumunu sunucuya bildirir; panel makinenin durumunu buradan bilir:
# - Başlarken: "başladım". Önceki çalışma düzgün kapanmadan bittiyse (running.flag kaldıysa: Görev Yöneticisi'nden
#   öldürüldü, çöktü, elektrik kesildi) bunu da söyler. Çökerse ya da öldürülürse Windows onu 10 saniye sonra
#   yeniden başlatır (kurulum servis ayarlarına "hata olursa yeniden başlat" yazar); Hizmetler'den durdurulursa
#   durmuş kalır.
# - Dururken: "durduruluyorum" ya da "bilgisayar kapanıyor".
# - 10 saniyede bir: kendi klasöründe silinen ya da değişen program dosyası var mı, Windows'ta servis kaydı
#   kaldırma kodu olmadan silinmiş mi (sc delete)? Silinmişse bunu bildirir, kendi dosyalarını siler ve durur.
RUNNING_FLAG = os.path.join(DATA_DIR, "running.flag")   # servis çalışırken var; düzgün durunca silinir
GUARD_SECONDS = 10
# Servisin kendisinin yazdığı dosyalar ve klasörler: izlenmez
OWN_FILES = {"removed.flag", "setup.json", "linked.json"}   # veriler DATA_DIR'de; burada sadece bunlar
OWN_DIRS = {"logs", "__pycache__"}
APP_ID = "{3D1E84F5-267C-4E97-AE27-308A456DE81C}_is1"   # kurulumun Uygulamalar listesindeki kaydı (setup betiğindeki AppId)
TRAY_EXE = "superbackup-tray.exe"
ERROR_SERVICE_DOES_NOT_EXIST = 1060
ERROR_SERVICE_MARKED_FOR_DELETE = 1072
service_stop_event = None   # servisin durma olayı (zorla kaldırılınca servis kendini durdurur)


def file_snapshot():
    """Servisin klasöründeki program dosyaları: {göreli yol: (boyut, değişme zamanı)}"""
    snapshot = {}
    for root, dirs, files in os.walk(BASE_DIR):
        dirs[:] = [d for d in dirs if d not in OWN_DIRS]
        for name in files:
            path = os.path.join(root, name)
            relative = os.path.relpath(path, BASE_DIR)
            if relative in OWN_FILES or name.endswith((TEMP_SUFFIX, ".pyc")):
                continue
            try:
                info = os.stat(path)
            except OSError:
                continue
            snapshot[relative] = (info.st_size, info.st_mtime_ns)
    return snapshot


def force_removed():
    """Servis Windows'tan kaldırma kodu olmadan silindi mi? (sc delete: servis "silinmek üzere" işaretlenir,
    durunca silinir.) Servisin ayarını değiştirmeyi deneyince Windows bunu söyler."""
    import pywintypes
    try:
        manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
        try:
            handle = win32service.OpenService(manager, BackupService._svc_name_, win32service.SERVICE_CHANGE_CONFIG)
            try:
                no_change = win32service.SERVICE_NO_CHANGE
                win32service.ChangeServiceConfig(handle, no_change, no_change, no_change,
                                                 None, None, False, None, None, None, None)
            finally:
                win32service.CloseServiceHandle(handle)
        finally:
            win32service.CloseServiceHandle(manager)
    except pywintypes.error as error:
        return error.winerror in (ERROR_SERVICE_MARKED_FOR_DELETE, ERROR_SERVICE_DOES_NOT_EXIST)
    return False


def clean_up_forced():
    """Zorla kaldırıldıktan sonra geride kalanları sil: tepsi programı ve açılış kaydı, Uygulamalar listesindeki
    satır, klasördeki her şey. Kullanımda olan dosyalar (servisin kendi exe'si gibi) bilgisayar yeniden
    başlarken silinir (Windows'un "yeniden başlatmada sil" özelliği)."""
    import winreg
    import win32file
    subprocess.run(["taskkill", "/F", "/IM", TRAY_EXE], capture_output=True)
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, "SuperBackup")
    except OSError:
        pass
    try:
        winreg.DeleteKey(winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\\" + APP_ID)
    except OSError:
        pass
    logging.shutdown()   # log dosyaları kapansın, silinebilsin

    def remove(path, is_dir):
        try:
            os.rmdir(path) if is_dir else os.remove(path)
        except OSError:
            try:
                win32file.MoveFileEx(path, None, win32file.MOVEFILE_DELAY_UNTIL_REBOOT)
            except Exception:
                pass

    shutil.rmtree(DATA_DIR, ignore_errors=True)   # kimlik, ayarlar, loglar
    for root, dirs, files in os.walk(BASE_DIR, topdown=False):
        for name in files:
            remove(os.path.join(root, name), False)
        for name in dirs:
            remove(os.path.join(root, name), True)
    remove(BASE_DIR, True)


def guard_loop(unexpected):
    """Ayrı thread: sunucuya "başladım" der, sonra 10 saniyede bir dosyalara ve zorla kaldırmaya bakar."""
    global removing
    baseline = file_snapshot()
    reported = set()
    announced = False
    while not stopping.wait(GUARD_SECONDS):
        if removing or machine is None:
            continue
        try:
            if not announced:
                status, _, _ = api_call("/machine/started", {"unexpected": unexpected})
                announced = status in (200, 401)
            if force_removed():
                removing = True
                log.warning("log.force_removed")
                report_logs()
                api_call("/machine/force-removed", {})
                clean_up_forced()
                if service_stop_event is not None:
                    win32event.SetEvent(service_stop_event)   # servis durur; Windows kaydını o an siler
                return
            now = file_snapshot()
            deleted = sorted(p for p in baseline if p not in now and p not in reported)
            changed = sorted(p for p in baseline if p in now and now[p] != baseline[p] and p not in reported)
            if deleted or changed:
                log.warning("log.files_changed_here", files=", ".join(deleted + changed))
                status, _, _ = api_call("/machine/files-changed", {"deleted": deleted, "changed": changed})
                if status == 200:
                    reported.update(deleted + changed)
        except (OSError, ValueError):
            pass   # sunucuya ulaşılamadı: bir sonraki turda tekrar denenir


def announce_stop(reason):
    """Servis düzgün dururken: sunucuya söyle (reason: "stop" ya da "shutdown") ve running.flag'i sil."""
    if not removing and machine is not None:
        try:
            api_call("/machine/stopping", {"reason": reason}, timeout=3)
        except (OSError, ValueError):
            pass
    try:
        os.remove(RUNNING_FLAG)
    except OSError:
        pass


class BackupService(win32serviceutil.ServiceFramework):
    # Windows'ta Hizmetler (services.msc) ekranında görünen ad ve açıklama
    _svc_name_ = "superbackup-service"
    _svc_display_name_ = "SuperBackup Service"
    _svc_description_ = ("Backs up folders on this computer to the destinations set in the company's SuperBackup "
                         "panel. To remove it, use the SuperBackup tray icon (Remove) with a removal code.")

    def __init__(self, args):
        global service_stop_event
        super().__init__(args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)
        service_stop_event = self.stop_event
        self.stop_reason = None   # "stop" (Hizmetler'den durduruldu) / "shutdown" (bilgisayar kapanıyor)

    def SvcStop(self):
        self.stop_reason = self.stop_reason or "stop"
        log.info("log.service_stopping")
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        stopping.set()
        win32event.SetEvent(self.stop_event)

    def SvcShutdown(self):
        # Bilgisayar kapanıyor: Windows servise bunu ayrıca söyler (bu metot olduğu için)
        self.stop_reason = "shutdown"
        self.SvcStop()

    def SvcDoRun(self):
        global last_api_check, last_status_report, API_URL
        # Veri klasörü: sadece SYSTEM; kurulumun bıraktığı bilgileri al, sunucunun adresini oku
        try:
            secure_data_dir()
            take_setup()
            API_URL = read_json(SERVER_PATH)["api_url"]
        except (OSError, ValueError, KeyError):
            servicemanager.LogErrorMsg("SuperBackup: server.json could not be read in " + DATA_DIR)
            raise
        reload_config()   # önce ayarları oku: loglar doğru klasöre gitsin
        log.info("log.service_started")
        load_state()
        load_history()
        pool = ThreadPoolExecutor(WORKERS)
        threading.Thread(target=restore_loop, daemon=True).start()   # geri yükleme istekleri
        threading.Thread(target=pipe_server, daemon=True).start()    # tepsi ikonunun istekleri (About, Remove)
        # Önceki çalışma düzgün kapandı mı? (running.flag kaldıysa hayır)
        unexpected = os.path.exists(RUNNING_FLAG)
        try:
            with open(RUNNING_FLAG, "w", encoding="utf-8") as f:
                f.write(now_text())
        except OSError:
            pass
        threading.Thread(target=guard_loop, args=(unexpected,), daemon=True).start()   # bekçi

        try:
            while True:
                # Belirli aralıklarla API'ye sor, işler değiştiyse config.json'ı güncelle
                if time.time() - last_api_check >= API_CHECK_SECONDS:
                    last_api_check = time.time()
                    if machine is None:
                        register_machine()   # ilk açılışta kurulum koduyla API'ye kaydol (kimlik yoksa)
                    sync_from_api()

                reload_config()
                now = datetime.now()

                for job in jobs:
                    key = (job["source"], job["target"])

                    # Bu işin dosyaları hâlâ kopyalanıyorsa tekrar başlatma
                    with running_lock:
                        if key in running:
                            continue

                    try:
                        # Ne yapılacak: normal çalışma mı, yeniden deneme mi, hiçbiri mi?
                        action = None
                        if is_due(job, key, now):
                            action = "run"
                        else:
                            with running_lock:
                                retry = retries.get(key)
                                if retry and not retry.get("started") and time.time() >= retry["at"]:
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

                        if action == "run":
                            # Zamanı gelen normal çalışma bekleyen yeniden denemenin yerini alır
                            with running_lock:
                                retries.pop(key, None)
                                last_runs[key] = now
                            last_schedules[key] = job["schedule"]
                            save_state()
                            log.info("log.job_started", backup_type=job.get("backup_type", "full"),
                                     source=job["source"], target=job["target"])
                            folder = now.strftime(FOLDER_FORMAT)   # bu çalışmanın hedefteki tarih klasörü
                            paths = list_files(job["source"])
                            verify = {}
                            if job.get("backup_type", "full") == "incremental":
                                # Her dosya için tek soru: tam bu hali daha önce yedeklendi mi? (kayıttan; yedeklendiyse hangi klasörde)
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
                            if not paths:
                                log.info("log.job_nothing_to_copy", source=job["source"], target=job["target"])
                                continue
                            if len(paths) > len(verify):   # klasör sadece en az bir dosya kopyalanacaksa oluşur
                                log.info("log.job_folder", folder=folder)
                            start_job(pool, job, key, paths, get_retry(job)["count"], folder, verify)

                        else:
                            # Sadece hatalı dosyaları tekrar kopyala. Kayıt, deneme bitene kadar
                            # state.json'da kalır; servis bu sırada yeniden başlarsa deneme tekrar yapılır
                            with running_lock:
                                retry = retries[key]
                                retry["started"] = True
                            log.info("log.job_retrying", count=len(retry["paths"]), source=job["source"], target=job["target"])
                            start_job(pool, job, key, retry["paths"], retry["left"],
                                      retry.get("folder") or now.strftime(FOLDER_FORMAT))

                    except Exception:
                        log.exception("log.job_error", source=job["source"], target=job["target"])
                        continue

                if removing:
                    # Kaldırılıyor: dosya yazma; kaldırıcı servisi birazdan durduracak
                    if win32event.WaitForSingleObject(self.stop_event, 1000) == win32event.WAIT_OBJECT_0:
                        break
                    continue
                status = build_status()
                write_status(status)
                # Belirli aralıklarla durumu API'ye gönder (panelde sonuçlar ve ilerleme)
                if time.time() - last_status_report >= STATUS_REPORT_SECONDS:
                    last_status_report = time.time()
                    report_status(status)
                    report_logs()
                write_history()

                if win32event.WaitForSingleObject(self.stop_event, 1000) == win32event.WAIT_OBJECT_0:
                    break
        except Exception:
            log.exception("log.service_crashed")
            raise
        finally:
            # Çalışan thread'lere dur de, sırada bekleyenleri hiç başlatma, bitmelerini bekle
            stopping.set()
            pool.shutdown(wait=True, cancel_futures=True)
            if not removing:
                write_status(build_status())
                write_history()
            if self.stop_reason:
                announce_stop(self.stop_reason)   # çökmede çağrılmaz: running.flag kalır, sonra bildirilir

        log.info("log.service_stopped")
        if removing:
            # Kaldırılıyor: makineye özel bütün veriler (kimlik, ayarlar, loglar) silinir
            logging.shutdown()
            shutil.rmtree(DATA_DIR, ignore_errors=True)


if __name__ == "__main__":
    # Kurulu (derlenmiş) servis: Windows servisi kurulumda "sc create" ile kaydedilir, exe argümansız başlatılır.
    if len(sys.argv) == 1 and COMPILED:
        # Windows servisi başlatıyor (exe argümansız çalıştırıldı): servisi Windows'un servis yöneticisine bağla
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(BackupService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        # Komut satırı: install / start / stop / remove ... (kurulum dosyası da bunları kullanır)
        win32serviceutil.HandleCommandLine(BackupService)