"""Yerel hedeflerdeki yedeklerin panelin dışından silinmesini fark eder (sunucudaki bulut izleyicisinin yerel karşılığı).

Hedefi yerel ya da ağdaki bir klasör olan her iş için:
- Hedefteki yedek dosyalarının listesi (dizin) tutulur ve diskte saklanır (DATA_DIR/watch/): servis kapalıyken
  silinenler, açılışta yapılan tam karşılaştırmada bulunur.
- Yerel diskte işletim sistemi silmeyi anında haber verir (watchdog: Windows'ta ReadDirectoryChangesW, Linux'ta
  inotify). Ağ klasöründe (\\\\sunucu\\paylasim, ağ sürücüsü, NFS/SMB bağlantısı) anlık haber güvenilir değil: orada
  sadece tam karşılaştırma yapılır (6 saatte bir ve her yedekten önce). Anlık izleme kurulamazsa da (Linux'ta izleme
  sınırı dolarsa) aynısı yapılır.
- 6 saatte bir tam karşılaştırma yapılır (kaçan olay kalmasın).
- Silinen bir yedek dosyası GRACE saniye beklenir: aynı adla yenisi gelirse üstüne yazılmıştır, silme sayılmaz.
- Sadece tarih klasörlerinin (2026-12-07_02-00-00) içindeki dosyalar sayılır; servisin geçici dosyaları
  (.bksvc.part), geri dönüşüm klasörü ve servisin kendi silmeleri (saklama kuralı, panelden silme) sayılmaz.
- Silinenler ve geri gelenler sunucuya bildirilir (/machine/deletions); sorunu (tek bildirim, canlı sayı) sunucu açar.
  Sunucuya ulaşılamazsa diskte bekler, sonra gönderilir.
- Hedef klasör yoksa ve bulunduğu disk de yoksa (USB disk takılı değil) silme sayılmaz: hedefe ulaşılamıyor demektir.
"""
import hashlib
import json
import os
import queue
import threading
import time

GRACE = 15                    # silmeden sonra bekleme (saniye): üstüne yazma silme sayılmasın
FULL_EVERY = 6 * 3600         # tam karşılaştırma aralığı
EXPECT_SECONDS = 24 * 3600    # servisin kendi silmesi bu kadar süre beklenir
RETRY = 60                    # anlık izlemeyi kurma / sunucuya gönderme tekrar denemesi
SAVE_EVERY = 10               # dizin en fazla bu sıklıkta diske yazılır
BATCH = 5000                  # sunucuya bir seferde gönderilen en fazla yol
NETWORK_FS = {"cifs", "smb3", "smbfs", "nfs", "nfs4", "fuse.sshfs", "9p", "afs", "ceph", "glusterfs"}


def is_network(path):
    """Ağdaki klasör mü (anlık haber güvenilir değil)"""
    if os.name == "nt":
        if path.startswith("\\\\"):
            return True
        drive = os.path.splitdrive(os.path.abspath(path))[0]
        try:
            import ctypes
            return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 4   # DRIVE_REMOTE: ağ sürücüsü (Z:)
        except Exception:
            return False
    best, fstype = "", ""
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                point = parts[1].replace("\\040", " ")
                if (path == point or path.startswith(point.rstrip("/") + "/")) and len(point) > len(best):
                    best, fstype = point, parts[2]
    except OSError:
        return False
    return fstype in NETWORK_FS


class Target:
    """Bir hedef klasörün izleme durumu"""

    def __init__(self, root, job_id, path):
        self.root = root
        self.job_id = job_id
        self.path = path                    # dizinin diskteki dosyası
        self.index = set()                  # hedefteki yedek dosyaları ("2026-12-07_02-00-00/alt/a.txt.zip")
        self.flat = False                   # tarihsiz iş: hedefteki her dosya yedek ("alt/a.txt", "alt/a~<tarih>.txt")
        self.deleted = set()                # silindiği bilinen (geri gelmemiş) dosyalar
        self.unsent_deleted = set()         # sunucuya bildirilecek silinenler
        self.unsent_restored = set()        # sunucuya bildirilecek geri gelenler
        self.pending = {}                   # yol -> silme zamanı (GRACE bekleniyor)
        self.full_at = 0
        self.full_wanted = True             # açılışta tam karşılaştırma
        self.watch = None                   # watchdog'daki kaydı (anlık izleme)
        self.watch_retry = 0
        self.network = False
        self.mode = "starting"              # live | periodic | unreachable
        self.dirty = False
        self.saved_at = 0
        self.send_at = 0


class LocalWatch:
    """svc: servisin yardımcıları (jobs, lp, FOLDER_PATTERN, TEMP_SUFFIX, DATA_DIR, api_call, log, stopping)"""

    def __init__(self, svc):
        self.svc = svc
        self.events = queue.Queue()
        self.targets = {}                   # anahtar (normcase) -> Target
        self.expected = {}                  # (anahtar, tarih klasörü ya da tam yol) -> zaman
        self.lock = threading.Lock()
        self.observer = None
        self.folder = os.path.join(svc.DATA_DIR, "watch")

    # ---- servisin çağırdıkları ----
    @staticmethod
    def key(root):
        return os.path.normcase(os.path.abspath(root))

    def expect(self, root, folders):
        """Servis kendi siliyor ya da adını değiştiriyor (saklama kuralı, panelden silme, tarihsiz işte eski sürüm):
        bu tarih klasörlerindeki (tarihsiz işte adında bu tarih olan) ya da tam bu yoldaki silmeler sayılmaz"""
        with self.lock:
            for folder in folders:
                self.expected[(self.key(root), folder)] = time.time()

    def check_now(self, root):
        """Yedek başlıyor: ağ klasöründe (anlık haber yok) önce tam karşılaştırma"""
        with self.lock:
            target = self.targets.get(self.key(root))
            if target is not None and target.mode != "live":
                target.full_wanted = True

    def status(self):
        """Panel için: hedef -> izleme şekli (live: anlık, periodic: 6 saatte bir + her yedekten önce,
        unreachable: hedefe ulaşılamıyor)"""
        with self.lock:
            return {t.root: {"mode": t.mode, "checked_at": t.full_at and time.strftime(
                "%Y-%m-%dT%H:%M:%S", time.localtime(t.full_at))} for t in self.targets.values()}

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    # ---- yollar ----
    def rel(self, target, path):
        try:
            rel = os.path.relpath(path, target.root)
        except ValueError:
            return None   # başka sürücü
        if rel == "." or rel.startswith(".." + os.sep) or rel == "..":
            return "" if rel == "." else None
        return rel.replace(os.sep, "/")

    def is_backup(self, target, rel):
        # Servisin yazdığı bir yedek dosyası mı: tarih klasörünün içinde, geçici dosya değil. Tarihsiz işte hedefteki
        # her dosya (geri dönüşüm klasörü ve geçici dosyalar hariç)
        if not rel or rel.endswith(self.svc.TEMP_SUFFIX):
            return False
        if target.flat:
            return rel.split("/", 1)[0] != self.svc.RECYCLE_DIR
        return "/" in rel and self.svc.FOLDER_PATTERN.match(rel.split("/", 1)[0]) is not None

    def own(self, target, rel):
        # Servisin kendi silmesi mi: beklenen tarih klasöründe, adında beklenen tarih var (tarihsiz işte eski sürüm)
        # ya da tam bu yol bekleniyor
        root = self.key(target.root)
        keys = [rel.split("/", 1)[0], rel]
        version = self.svc.VERSION_RE.search(rel.rsplit("/", 1)[-1])
        if version:
            keys.append(version.group(0)[1:20])   # "~2026-12-27_02-00-00." -> tarih
        for item in keys:
            at = self.expected.get((root, item))
            if at is not None and time.time() - at < EXPECT_SECONDS:
                return True
        return False

    def scan(self, folder, base, target):
        """folder'ın altındaki yedek dosyaları (base'e göre yol)"""
        lp = self.svc.lp
        found = set()
        for dirpath, _, names in os.walk(lp(folder)):
            for name in names:
                rel = os.path.relpath(os.path.join(dirpath, name), lp(base)).replace(os.sep, "/")
                if self.is_backup(target, rel):
                    found.add(rel)
        return found

    def scan_target(self, target):
        lp = self.svc.lp
        if target.flat:
            return self.scan(target.root, target.root, target)   # tarihsiz iş: bütün hedef
        found = set()
        for name in os.listdir(lp(target.root)):
            if self.svc.FOLDER_PATTERN.match(name) and os.path.isdir(lp(os.path.join(target.root, name))):
                found |= self.scan(os.path.join(target.root, name), target.root, target)
        return found

    # ---- dizin (diskte) ----
    def load(self, target):
        try:
            with open(target.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        if data.get("root") != target.root:
            return
        target.index = set(data.get("index") or [])
        target.deleted = set(data.get("deleted") or [])
        target.unsent_deleted = set(data.get("unsent_deleted") or [])
        target.unsent_restored = set(data.get("unsent_restored") or [])

    def save(self, target, force=False):
        if not target.dirty or (not force and time.time() - target.saved_at < SAVE_EVERY):
            return
        data = {"root": target.root, "index": sorted(target.index), "deleted": sorted(target.deleted),
                "unsent_deleted": sorted(target.unsent_deleted), "unsent_restored": sorted(target.unsent_restored)}
        temp = target.path + ".tmp"
        try:
            os.makedirs(self.folder, exist_ok=True)
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(temp, target.path)
            target.dirty, target.saved_at = False, time.time()
        except OSError:
            pass

    # ---- olaylar ----
    def gone(self, target, rels):
        """Silindiği kesinleşen dosyalar (servisin kendi silmeleri hariç)"""
        for rel in rels:
            if self.own(target, rel) or rel in target.deleted:
                continue
            target.deleted.add(rel)
            target.unsent_deleted.add(rel)
            target.unsent_restored.discard(rel)
            target.dirty = True

    def appeared(self, target, rel):
        if not self.is_backup(target, rel):
            return
        target.index.add(rel)
        target.pending.pop(rel, None)   # aynı adla yenisi geldi: üstüne yazılmış, silme değil
        if rel in target.deleted:
            # Silinen dosya geri geldi (Geri Dönüşüm Kutusu'ndan)
            target.deleted.discard(rel)
            if rel in target.unsent_deleted:
                target.unsent_deleted.discard(rel)   # sunucu hiç duymadı
            else:
                target.unsent_restored.add(rel)
        target.dirty = True

    def removed(self, target, rel):
        # Bir dosya ya da klasör silindi (Windows silinenin klasör olduğunu söylemez: altındakilere de bakılır)
        now = time.time()
        if rel in target.index:
            target.index.discard(rel)
            target.pending[rel] = now
        prefix = rel + "/" if rel else ""
        for item in [r for r in target.index if r.startswith(prefix)]:
            target.index.discard(item)
            target.pending[item] = now
        target.dirty = True

    def handle(self, event):
        kind, path, dest, is_dir = event
        with self.lock:
            targets = list(self.targets.values())
        for target in targets:
            if kind in ("deleted", "moved"):
                rel = self.rel(target, path)
                if rel is not None:
                    self.removed(target, rel)
            created = dest if kind == "moved" else path if kind == "created" else None
            if created is None:
                continue
            rel = self.rel(target, created)
            if rel is None:
                continue
            if is_dir or os.path.isdir(self.svc.lp(created)):
                # Klasör geldi (geri alındı ya da taşındı): içindekiler de geldi
                top = rel.split("/", 1)[0]
                if rel and (target.flat or self.svc.FOLDER_PATTERN.match(top)):
                    for item in self.scan(created, target.root, target):
                        self.appeared(target, item)
            else:
                self.appeared(target, rel)

    def reachable(self, target):
        """Hedefin diski duruyor mu: hedef klasör ya da bulunduğu klasör var (USB disk çıkarılınca ikisi de yok)"""
        lp = self.svc.lp
        return os.path.isdir(lp(target.root)) or os.path.isdir(lp(os.path.dirname(os.path.abspath(target.root))))

    def flush(self, target):
        due = [rel for rel, at in target.pending.items() if time.time() - at >= GRACE]
        if not due:
            return
        if not self.reachable(target):
            # Disk çıkarıldı ya da ağ klasörü koptu (Windows bunu "klasör silindi" diye haber verebilir): silme
            # sayılmaz; disk gelince tam karşılaştırma yapılır
            target.index.update(due)
            for rel in due:
                del target.pending[rel]
            target.mode, target.full_wanted = "unreachable", True
            return
        for rel in due:
            del target.pending[rel]
        self.gone(target, due)

    # ---- tam karşılaştırma ----
    def full(self, target):
        lp = self.svc.lp
        if not self.reachable(target):
            target.mode = "unreachable"   # disk takılı değil ya da ağ klasörüne ulaşılamıyor: silme sayılmaz
            return
        if not os.path.isdir(lp(target.root)):
            current = set()   # hedef klasörün kendisi silinmiş
        else:
            try:
                current = self.scan_target(target)
            except OSError:
                target.mode = "unreachable"
                return
        self.gone(target, (target.index - current) - set(target.pending))
        for rel in target.deleted & current:
            self.appeared(target, rel)
        target.index = current | (target.index & set(target.pending))
        target.full_at, target.full_wanted, target.dirty = time.time(), False, True
        if target.mode == "unreachable":
            target.mode = "live" if target.watch is not None else "periodic"

    # ---- anlık izleme ----
    def start_observer(self):
        if self.observer is not None:
            return self.observer
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            return None
        events = self.events

        class Handler(FileSystemEventHandler):
            def on_created(self, event):
                events.put(("created", event.src_path, None, event.is_directory))

            def on_deleted(self, event):
                events.put(("deleted", event.src_path, None, event.is_directory))

            def on_moved(self, event):
                events.put(("moved", event.src_path, event.dest_path, event.is_directory))

        self.handler = Handler()
        self.observer = Observer()
        self.observer.daemon = True
        self.observer.start()
        return self.observer

    def watch(self, target):
        if target.network:
            target.mode = "periodic"
            return
        if target.watch is not None or time.time() < target.watch_retry:
            return
        observer = self.start_observer()
        try:
            if observer is None or not os.path.isdir(self.svc.lp(target.root)):
                raise OSError("not watchable")
            target.watch = observer.schedule(self.handler, target.root, recursive=True)
            target.mode = "live"
            target.full_wanted = True   # izleme kurulana kadar olanlar kaçmasın
        except Exception:
            # Hedef henüz yok (ilk yedekten önce) ya da izleme kurulamadı (Linux'ta izleme sınırı): 6 saatte bir bakılır
            target.watch, target.watch_retry = None, time.time() + RETRY
            if target.mode != "unreachable":
                target.mode = "periodic"

    def unwatch(self, target):
        if target.watch is not None and self.observer is not None:
            try:
                self.observer.unschedule(target.watch)
            except Exception:
                pass
        target.watch = None

    # ---- sunucu ----
    def send(self, target):
        if not (target.unsent_deleted or target.unsent_restored) or time.time() < target.send_at:
            return
        deleted, restored = sorted(target.unsent_deleted)[:BATCH], sorted(target.unsent_restored)[:BATCH]
        try:
            status, _ = self.svc.api_call("/machine/deletions", {"job_id": target.job_id, "target": target.root,
                                                                 "deleted": deleted, "restored": restored})
        except (OSError, ValueError):
            status = None
        if status == 200 or status == 404:   # 404: iş artık yok, bildirilecek bir şey kalmadı
            target.unsent_deleted.difference_update(deleted)
            target.unsent_restored.difference_update(restored)
            target.dirty = True
            if deleted and status == 200:
                self.svc.log.warning("log.local_deleted", target=target.root, count=len(deleted))
        else:
            target.send_at = time.time() + RETRY

    # ---- döngü ----
    def sync_targets(self):
        """İzlenecekler: hedefi yerel (ya da ağdaki) klasör olan işler"""
        wanted = {}
        for job in self.svc.jobs():
            if job.get("target_type") == "local" and job.get("id") is not None:
                wanted.setdefault(self.key(job["target"]), (job["target"], job["id"], job.get("dated") is False))
        with self.lock:
            for key in set(self.targets) - set(wanted):
                target = self.targets.pop(key)
                self.unwatch(target)
                try:
                    os.remove(target.path)   # iş silindi ya da hedefi değişti
                except OSError:
                    pass
            for key, (root, job_id, flat) in wanted.items():
                target = self.targets.get(key)
                if target is None:
                    name = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16] + ".json"
                    target = Target(root, job_id, os.path.join(self.folder, name))
                    target.network = is_network(root)
                    self.load(target)
                    self.targets[key] = target
                target.job_id = job_id
                if target.flat != flat:
                    # Düzen değişti (tarihli <-> tarihsiz): yedek sayılan dosyalar başka, dizin baştan kurulur
                    target.flat, target.index = flat, set()
                    target.full_wanted, target.dirty = True, True
        # Eski beklenen silmeler
        with self.lock:
            for item in [k for k, at in self.expected.items() if time.time() - at > EXPECT_SECONDS]:
                del self.expected[item]

    def step(self):
        """Bir tur (testler de bunu çağırır)"""
        self.sync_targets()
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            self.handle(event)
        with self.lock:
            targets = list(self.targets.values())
        for target in targets:
            if target.watch is not None and not os.path.isdir(self.svc.lp(target.root)):
                self.unwatch(target)   # hedef klasör silindi ya da disk çıkarıldı
                target.full_wanted = True
            self.watch(target)
            if target.full_wanted or time.time() - target.full_at >= FULL_EVERY:
                self.full(target)
            self.flush(target)
            self.send(target)
            self.save(target)

    def run(self):
        while not self.svc.stopping.is_set():
            try:
                self.step()
            except Exception:
                self.svc.log.exception("log.local_watch_failed")
                self.svc.stopping.wait(RETRY)
            self.svc.stopping.wait(1)
        with self.lock:
            targets = list(self.targets.values())
        for target in targets:
            self.save(target, force=True)
