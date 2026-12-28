"""Silinme izleyicisi (backup-watcher servisi): bulut hedeflerindeki yedekler panelin dışından silinirse fark eder.

API'den ayrı çalışır (API'yi yavaşlatmasın, takılırsa paneli etkilemesin); veritabanını ve bildirim gönderme
kodunu API ile paylaşır. Her şirketin her bulut hesabı (pCloud, Drive) için bir thread:
- Hedeflerin altındaki bütün dosyaların listesi tutulur (dizin: kimlik -> hedef, yol). Diskte de saklanır
  (watch_state/): izleyici kapalıyken silinenler, açılınca yapılan tam listeyle karşılaştırılıp bulunur.
- Bulutun değişiklik akışı izlenir: pCloud'da bağlantı bir olay gelene kadar bekler (silme olduğu an haber gelir),
  Drive 30 saniyede bir sorulur. 6 saatte bir de tam liste alınıp karşılaştırılır (kaçan olay kalmasın).
- Silinen bir yedek dosyası GRACE saniye beklenir: aynı adla yenisi gelirse üstüne yazılmıştır, silme sayılmaz.
- Sistemin kendi silmeleri (saklama kuralı, panelden silme: expected_deletions) sayılmaz.
- Servisler de yerel hedeflerdeki silmeleri bildirir (/machine/deletions); aynı sayma ve sorun kodu kullanılır.
- Sayılan silmeler deleted_copies'e yazılır; işin "backups_deleted" sorunu açılır (tek bildirim) ya da açıksa sayısı
  güncellenir (bildirim yok). Panel sayıyı canlı gösterir. Dosyalar geri gelirse (çöp kutusundan) sorun kapanır.

Çalıştırma (sunucuda, api klasöründe): ../venv/bin/python -u watcher.py
"""
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select

import api   # bildirim, sorun ve olay akışı API ile aynı kodla
import cloud
from cloud import CloudError
from models import (CloudAccount, DeletedCopy, ExpectedDeletion, Job, JobArchive, Machine, Problem, Session,
                    WatchState)

GRACE = 15                    # silme olayından sonra bekleme (saniye): üstüne yazma silme sayılmasın
FULL_EVERY = 6 * 3600         # tam karşılaştırma aralığı
WAIT = {"pcloud": 60}         # değişiklik akışında en fazla bekleme (pCloud bağlantıyı olay gelene kadar tutar)
POLL = {"gdrive": 30}         # bekletmeyen bulutlarda sorma aralığı
RETRY = 60                    # hata olunca tekrar deneme
EXPECTED_HOURS = 24           # sistemin kendi silmesi bu kadar süre beklenir
KIND = "backups_deleted"
STATE_DIR = os.path.join(cloud.API_DIR, "watch_state")
log = logging.getLogger("watcher")


def now_text():
    return datetime.now().isoformat(timespec="seconds")


def backup_path(rel, flat=False):
    # Servisin yazdığı bir yedek dosyası mı: ilk klasör tarih klasörü (2026-12-07_02-00-00). Tarihsiz işte hedefteki
    # her dosya (geri dönüşüm klasörü, servisin geçici ve deneme dosyaları hariç)
    if flat:
        name = rel.rsplit("/", 1)[-1]
        return (bool(rel) and rel.split("/", 1)[0] != "_bykup_recycle" and not name.endswith(".bksvc.part")
                and not name.startswith(".bksvc-probe"))
    return "/" in rel and api.BACKUP_FOLDER.match(rel.split("/", 1)[0]) is not None


VERSION_DATE = re.compile(r"~(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})(\.|$)")   # tarihsiz işte eski sürümün adındaki tarih


def flat_target(db, machine_id, job_id, kind, target):
    # Hedefin sahibi (iş, yoksa aynı hedefli arşiv) tarihsiz mi
    if job_id:
        return api.job_is_flat(db.get(Job, job_id))
    return any(api.archive_flat(a) for a in db.scalars(select(JobArchive).where(
        JobArchive.machine_id == machine_id, JobArchive.target_type == kind, JobArchive.target == target)))


def own_deletion(rel, expected):
    # Sistemin kendi silmesi mi: tarih klasörü beklenen, adındaki sürüm tarihi beklenen ya da tam bu yol bekleniyor
    version = VERSION_DATE.search(rel.rsplit("/", 1)[-1])
    return rel.split("/", 1)[0] in expected or rel in expected or (version is not None and version.group(1) in expected)


# ---- sayma ve sorun (bulut izleyicisi ve servislerin yerel bildirimi (/machine/deletions) ortak kullanır) ----
def record_deleted(db, account_id, kind, machine_id, job_id, source, target, rels):
    """Silinen yedek dosyaları: yedek olmayanlar, sistemin kendi silmeleri ve zaten bilinenler ayıklanır, kalanlar
    deleted_copies'e yazılır ve işin sorunu açılır / sayısı güncellenir. Eklenen yolları döndürür."""
    flat = flat_target(db, machine_id, job_id, kind, target)
    rels = [rel for rel in dict.fromkeys(rels) if isinstance(rel, str) and backup_path(rel, flat)]
    since = (datetime.now() - timedelta(hours=EXPECTED_HOURS)).isoformat(timespec="seconds")
    expected = set(db.scalars(select(ExpectedDeletion.folder).where(
        ExpectedDeletion.machine_id == machine_id, ExpectedDeletion.target_type == kind,
        ExpectedDeletion.target == target, ExpectedDeletion.created_at >= since)))
    rels = [rel for rel in rels if not own_deletion(rel, expected)]
    known = set(db.scalars(select(DeletedCopy.path).where(
        DeletedCopy.machine_id == machine_id, DeletedCopy.target_type == kind, DeletedCopy.target == target)))
    rels = [rel for rel in rels if rel not in known]
    if not rels:
        return []
    for rel in rels:
        db.add(DeletedCopy(machine_id=machine_id, job_id=job_id, target_type=kind, target=target, path=rel,
                           deleted_at=now_text()))
    db.flush()
    update_problem(db, account_id, kind, machine_id, job_id, source, target, last=rels[-1])
    log.warning("%d backup file(s) deleted outside the panel: %s %s", len(rels), kind, target)
    return rels


def record_restored(db, account_id, kind, machine_id, job_id, source, target, rels):
    """Silinen dosyalar geri geldi: listeden çıkar, sorunu güncelle (hepsi geldiyse kapanır)"""
    rels = [rel for rel in rels if isinstance(rel, str)]
    if not rels:
        return
    result = db.execute(delete(DeletedCopy).where(
        DeletedCopy.machine_id == machine_id, DeletedCopy.target_type == kind, DeletedCopy.target == target,
        DeletedCopy.path.in_(rels)))
    if result.rowcount:
        update_problem(db, account_id, kind, machine_id, job_id, source, target)


def update_problem(db, account_id, kind, machine_id, job_id, source, target, last=None):
    # Sorunun sayısı deleted_copies'ten; açık değilse açılır (tek bildirim), açıksa sadece güncellenir.
    # Hiç silinen kalmadıysa (hepsi geri geldi) kapanır ("geri geldi" bildirimi).
    count = db.scalar(select(func.count()).select_from(DeletedCopy).where(
        DeletedCopy.machine_id == machine_id, DeletedCopy.job_id == job_id))
    problem = db.get(Problem, (machine_id, KIND, job_id))
    machine = db.get(Machine, machine_id)
    job_text = source + " -> " + target
    rows = [("mail.row.source", source, True), ("mail.row.target", {"target": target, "type": kind}, True)]
    if count == 0:
        if problem is not None:
            api.close_problem(db, account_id, machine_id, machine.name, KIND, job_id, job_text, rows)
        return
    params = dict((problem.params or {}) if problem is not None else {}, count=count, target=target, type=kind,
                  job=job_text)
    if last is not None:
        params.update(last_at=now_text(), last_path=last)
    api.panel_mark(db, account_id, "overview")   # silinme sayısı panelde canlı artsın (kayıt bitince zil)
    if problem is None:
        api.open_problem(db, account_id, machine_id, machine.name, KIND, job_id, job_text,
                         rows + [("mail.row.deleted", str(count), False)], params)
    else:
        problem.params = params



class Watch(threading.Thread):
    """Bir şirketin bir bulut hesabının izleyicisi"""

    def __init__(self, account_id, kind):
        super().__init__(daemon=True, name="watch-%s-%s" % (account_id, kind))
        self.account_id, self.kind = account_id, kind
        self.module = cloud.kind_module(kind)
        self.items = {}          # kimlik -> (hedef, yol, klasör mü)
        self.pending = {}        # (hedef, yol) -> silme olayının zamanı (GRACE bekleniyor)
        self.deleted = set()     # deleted_copies'teki (hedef, yol): geri gelirse sorun güncellensin
        self.watched = ()        # izlenen hedefler (işler ve arşivler değişince tam liste yeniden alınır)
        self.cursor = None
        self.full_at = 0
        self.stop = threading.Event()
        self._access = (None, 0)

    # ---- bulut erişimi ----
    def access(self):
        access, until = self._access
        if access and until - time.time() > 300:
            return access
        with Session() as db:
            row = db.scalar(select(CloudAccount).where(CloudAccount.account_id == self.account_id,
                                                       CloudAccount.kind == self.kind))
        if row is None:
            raise CloudError("cloud.token_invalid", error="cloud account removed")
        access = self.module.access(cloud.unseal(row.secret))
        self._access = (access, time.time() + access.get("expires_in", 3600))
        return access

    def targets(self):
        # Bu bulut hesabındaki işlerin ve arşivlerin hedefleri
        with Session() as db:
            machines = select(Machine.id).where(Machine.account_id == self.account_id)
            jobs = db.scalars(select(Job.target).where(Job.target_type == self.kind, Job.machine_id.in_(machines)))
            archives = db.scalars(select(JobArchive.target).where(JobArchive.target_type == self.kind,
                                                                  JobArchive.account_id == self.account_id))
            return tuple(sorted(set(jobs) | set(archives)))

    # ---- diskteki dizin ----
    def state_path(self):
        return os.path.join(STATE_DIR, "%s-%s.json" % (self.account_id, self.kind))

    def load(self):
        try:
            with open(self.state_path(), encoding="utf-8") as f:
                return {key: tuple(value) for key, value in json.load(f).items()}
        except (OSError, ValueError):
            return {}

    def save(self):
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        temp = self.state_path() + ".tmp"
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            json.dump(self.items, f)
        os.replace(temp, self.state_path())

    def set_state(self, **fields):
        with Session() as db, db.begin():
            row = db.get(WatchState, (self.account_id, self.kind))
            if row is None:
                row = WatchState(account_id=self.account_id, kind=self.kind)
                db.add(row)
            for name, value in fields.items():
                setattr(row, name, value)

    # ---- tam liste ----
    def full(self):
        access = self.access()
        self.watched = self.targets()
        new = {}
        for target in self.watched:
            for key, (rel, folder) in self.module.watch_list(access, target).items():
                new[key] = (target, rel, folder)
        old = self.items or self.load()
        if old:
            # İzleyici kapalıyken (ya da kaçan olaylarla) silinenler: eski dizinde olup yenisinde olmayan dosyalar
            present = {(t, r) for t, r, folder in new.values() if not folder}
            gone = [(t, r) for t, r, folder in old.values() if not folder and t in self.watched and (t, r) not in present]
            self.count(gone)
        self.items = new
        with Session() as db:
            self.deleted = {(row.target, row.path) for row in db.scalars(select(DeletedCopy).where(
                DeletedCopy.target_type == self.kind, DeletedCopy.machine_id.in_(
                    select(Machine.id).where(Machine.account_id == self.account_id))))}
        for target, rel, folder in new.values():
            if not folder and (target, rel) in self.deleted:
                self.restored(target, rel)
        self.save()
        self.full_at = time.time()
        self.set_state(full_at=now_text())

    # ---- değişiklik olayları ----
    def apply(self, events):
        for event in events:
            if event["type"] == "delete":
                item = self.items.pop(event["id"], None)
                if item is None:
                    continue
                target, rel, folder = item
                if folder:
                    # Klasör silindi: altındaki her şey de gitti
                    prefix = rel + "/" if rel else ""
                    for key in [k for k, (t, r, _) in self.items.items() if t == target and r.startswith(prefix)]:
                        t, r, f = self.items.pop(key)
                        if not f:
                            self.pending[(t, r)] = time.time()
                else:
                    self.pending[(target, rel)] = time.time()
                continue
            parent = self.items.get(event.get("parent"))
            if parent is None or not parent[2] or not event.get("name"):
                # Yedeklerin dışına taşındı: yedek açısından silinmiş demek; hiç bilinmiyorsa ilgimiz yok
                if event["id"] in self.items:
                    self.apply([{"type": "delete", "id": event["id"]}])
                continue
            target = parent[0]
            rel = (parent[1] + "/" if parent[1] else "") + event["name"]
            old = self.items.get(event["id"])
            if old and old[2] and (old[0], old[1]) != (target, rel):
                # Klasör taşındı ya da adı değişti: altındakilerin yolu da değişir
                prefix = old[1] + "/"
                for key, (t, r, f) in list(self.items.items()):
                    if t == old[0] and r.startswith(prefix):
                        self.items[key] = (target, rel + "/" + r[len(prefix):], f)
            self.items[event["id"]] = (target, rel, event.get("folder", False))
            self.pending.pop((target, rel), None)   # aynı adla yenisi geldi: üstüne yazılmış, silme değil
            if not event.get("folder") and (target, rel) in self.deleted:
                self.restored(target, rel)

    def flush(self):
        due = [key for key, at in self.pending.items() if time.time() - at >= GRACE]
        for key in due:
            del self.pending[key]
        if due:
            self.count(due)

    # ---- veritabanı: sorunlar ----
    def owner(self, db, target):
        # Hedefin sahibi: iş (yoksa arşiv). (makine, iş numarası (arşivse 0), kaynak, olay yazısı)
        machines = select(Machine.id).where(Machine.account_id == self.account_id)
        job = db.scalar(select(Job).where(Job.target_type == self.kind, Job.target == target,
                                          Job.machine_id.in_(machines)))
        if job is not None:
            return job.machine_id, job.id, job.source
        archive = db.scalar(select(JobArchive).where(JobArchive.target_type == self.kind, JobArchive.target == target,
                                                     JobArchive.account_id == self.account_id))
        if archive is not None:
            return archive.machine_id, 0, archive.source
        return None

    def count(self, paths):
        """Silinen yedek dosyaları: hedefin sahibine (iş ya da arşiv) göre sayılır"""
        by_target = {}
        for target, rel in paths:
            by_target.setdefault(target, []).append(rel)
        for target, rels in by_target.items():
            with Session() as db, db.begin():
                owner = self.owner(db, target)
                if owner is None:
                    continue
                added = record_deleted(db, self.account_id, self.kind, *owner, target, rels)
                self.deleted.update((target, rel) for rel in added)

    def restored(self, target, rel):
        # Silinen dosya geri geldi (çöp kutusundan): listeden çıkar, sorunu güncelle
        self.deleted.discard((target, rel))
        with Session() as db, db.begin():
            owner = self.owner(db, target)
            if owner is not None:
                record_restored(db, self.account_id, self.kind, *owner, target, [rel])

    # ---- döngü ----
    def step(self):
        """Bir tur: gerekiyorsa tam liste, sonra değişiklik akışı. Testler de bunu çağırır."""
        if self.cursor is None:
            with Session() as db:
                row = db.get(WatchState, (self.account_id, self.kind))
                stored = row.cursor if row else None
            # Akışın yeri listeden önce alınır: liste alınırken olanlar da akışta görünsün
            self.cursor = self.module.watch_cursor(self.access())
            self.full()
            if stored is None:
                self.set_state(cursor=self.cursor)
        elif time.time() - self.full_at >= FULL_EVERY or self.targets() != self.watched:
            self.full()
        events, self.cursor = self.module.watch_changes(self.access(), self.cursor, WAIT.get(self.kind, 30))
        self.apply(events)
        self.flush()
        if events:
            self.save()
        self.set_state(cursor=self.cursor, status="ok", error=None, checked_at=now_text())

    def run(self):
        while not self.stop.is_set():
            try:
                started = time.time()
                self.step()
                if self.kind in POLL:
                    self.stop.wait(POLL[self.kind] if not self.pending else 5)
                elif time.time() - started < 1:
                    self.stop.wait(2)   # bulut beklemeden döndü: art arda sormayalım
            except CloudError as error:
                log.warning("watch %s/%s: %s %s", self.account_id, self.kind, error.code, error.params)
                self.set_state(status="error", error=error.code, checked_at=now_text())
                self.cursor = None if error.code == "cloud.token_invalid" else self.cursor
                self.stop.wait(RETRY)
            except Exception as error:
                log.exception("watch %s/%s failed", self.account_id, self.kind)
                self.set_state(status="error", error=str(error)[:200], checked_at=now_text())
                self.stop.wait(RETRY)


def wanted():
    # İzlenecekler: bulut hesabı olan ve o türden işi ya da arşivi bulunan şirketler
    with Session() as db:
        rows = db.execute(select(CloudAccount.account_id, CloudAccount.kind)).all()
        result = set()
        for account_id, kind in rows:
            machines = select(Machine.id).where(Machine.account_id == account_id)
            if (db.scalar(select(Job.id).where(Job.target_type == kind, Job.machine_id.in_(machines)).limit(1))
                    or db.scalar(select(JobArchive.id).where(JobArchive.target_type == kind,
                                                             JobArchive.account_id == account_id).limit(1))):
                result.add((account_id, kind))
        # Eski beklenen silmeler temizlenir
        cutoff = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")
        db.execute(delete(ExpectedDeletion).where(ExpectedDeletion.created_at < cutoff))
        db.commit()
    return result


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    api.RING_REMOTE = True   # ayrı programız: panel zilini API'ye /internal/ring ile ilettiriyoruz
    watches = {}
    log.info("watcher started")
    while True:
        try:
            current = wanted()
        except Exception:
            log.exception("could not read accounts")
            current = set(watches)
        for key in current - set(watches):
            watches[key] = Watch(*key)
            watches[key].start()
        for key in set(watches) - current:
            watches.pop(key).stop.set()   # iş ya da bulut hesabı kalmadı
        for key, watch in list(watches.items()):
            if not watch.is_alive():
                watches[key] = Watch(*key)
                watches[key].start()
        time.sleep(30)


if __name__ == "__main__":
    main()
