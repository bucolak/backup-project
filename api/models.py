"""Veritabanı: bağlantı ve tablolar (SQLAlchemy).

Her tablo bir Python sınıfı; sınıfın her alanı bir sütun (EF Core'daki entity sınıfları gibi).
Sorgular bu sınıflarla yazılır, SQLAlchemy onları kullanılan veritabanının diline çevirir.
Hangi veritabanı: DATABASE_URL ortam değişkeni; yoksa api klasöründeki backup.db (SQLite).
PostgreSQL'e geçmek için sadece bu adres değişir: postgresql+psycopg://kullanıcı:şifre@sunucu/veritabanı

Tablo yapısı değişince (sütun eklendi, silindi ...) migrations/versions altına yeni bir migration yazılır
ve veritabanına "alembic upgrade head" ile uygulanır (EF Core'daki migration'lar gibi).

Zamanlar ISO yazısı olarak tutulur ("2026-11-30T03:00:00"): servisler ve panel de bu biçimi kullanıyor.
"""
import json
import os

from sqlalchemy import JSON, ForeignKey, Integer, Text, UniqueConstraint, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backup.db")
DATABASE_URL = os.environ.get("DATABASE_URL") or "sqlite:///" + DB_PATH

# JSON sütunları yazılırken Türkçe harfler kaçışsız (ü, ü değil) yazılır: loglarda arama bulabilsin
engine = create_engine(DATABASE_URL, json_serializer=lambda value: json.dumps(value, ensure_ascii=False))


# Her istek kendi oturumunu (Session) açar: "with Session() as db, db.begin():" bloğu bitince değişiklikler kaydedilir
# (commit), blokta hata çıkarsa hiçbiri kaydedilmez (rollback). expire_on_commit=False: kayıttan sonra da
# nesnelerin alanları okunabilsin.
Session = sessionmaker(engine, expire_on_commit=False)


@event.listens_for(engine, "connect")
def sqlite_foreign_keys(connection, record):
    # SQLite'ta yabancı anahtar kuralları (ON DELETE CASCADE) varsayılan olarak kapalı: her bağlantıda açılır.
    # PostgreSQL'de hep açık, orada bir şey yapılmaz.
    if engine.dialect.name == "sqlite":
        connection.execute("PRAGMA foreign_keys = ON")


class Base(DeclarativeBase):
    pass


# JSON olarak tutulan alanlar: Python'daki None veritabanına "null" yazısı değil boş (NULL) olarak yazılır
Json = JSON(none_as_null=True)


class Account(Base):
    # Panel hesapları (bir hesap = bir şirket): kayıt sayfasından ya da create_account.py ile açılır.
    # Şifrenin kendisi saklanmaz, rastgele salt ile PBKDF2 hash'i saklanır.
    # email: doğrulama, yeni tarayıcıda giriş ve şifre sıfırlama kodları buraya gider (hesaplar arasında tek)
    # email_verified_at: e-posta doğrulandığı an (boşsa doğrulanmamış: panele girilemez, 24 saatte silinir)
    __tablename__ = "accounts"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(Text, unique=True)
    salt: Mapped[str] = mapped_column(Text)
    iterations: Mapped[int] = mapped_column(Integer)
    hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str | None] = mapped_column(Text)
    company: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    email_verified_at: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(Text)   # panelin ve e-postaların dili (boşsa varsayılan dil)


class LoginSession(Base):
    # Panel oturumları. Tarayıcıdaki çerezde rastgele anahtarın kendisi, burada sadece SHA-256 hash'i durur
    # (veritabanı ele geçse bile oturum çalınamaz). 7 gün kullanılmayan oturum kapanır.
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"))
    created_at: Mapped[str | None] = mapped_column(Text)
    last_seen: Mapped[str] = mapped_column(Text)


class TrustedDevice(Base):
    # Hatırlanan tarayıcılar: girişte e-posta kodu girilip "30 gün hatırla" seçildiyse 30 gün kod sorulmaz.
    # Çerezdeki anahtarın sadece hash'i durur.
    __tablename__ = "trusted_devices"
    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"))
    created_at: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[str] = mapped_column(Text)
    device: Mapped[str | None] = mapped_column(Text)   # "Chrome · Windows" gibi


class AuthCode(Base):
    # E-postaya giden 6 haneli kodlar. purpose: verify (e-posta doğrulama), login (yeni tarayıcı), reset (şifre sıfırlama)
    # Tarayıcıya "pending" çereziyle rastgele bir bilet (ticket) verilir; burada biletin hash'i ve
    # kodun bilete bağlı hash'i durur. 15 dakika geçerli, en fazla 5 yanlış deneme, tek kullanımlık.
    # account_id boş olabilir: şifre sıfırlamada hesap yoksa da aynı şey olur (kimse hesap var mı öğrenemesin).
    __tablename__ = "auth_codes"
    ticket_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"))
    purpose: Mapped[str] = mapped_column(Text)
    code_hash: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    sent_at: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[str] = mapped_column(Text)
    remember: Mapped[int] = mapped_column(Integer, server_default="0")


class Machine(Base):
    # Makineler: servis kurulum koduyla (enroll_codes) kaydolur, bir kimlik (id) ve gizli anahtar alır.
    # Gizli anahtarın kendisi saklanmaz, sadece SHA-256 hash'i saklanır.
    # account_id: makinenin bağlı olduğu hesap.
    # state: active (çalışıyor) -> removal_pending (panelden kaldır dendi, makinenin haber vermesi bekleniyor)
    #        -> removed (servis makineden kaldırıldı; panelde "Removed machines" altında) -> deleted (panelden de
    #        silindi; görünmez ama satırı durur: logları ve olayları makinenin adıyla görünmeye devam etsin)
    # removed_via: nereden kaldırıldı (panel / tray / apps / command); removed_by: panelden kaldıran kullanıcı
    # removal_warned_at: kaldırma 24 saattir bekliyor diye hesabın e-postasına uyarı gittiği zaman (bir kere gider)
    # service_state: servisin kendi söylediği durum: running (çalışıyor) / stopped (biri durdurdu) /
    #                shutdown (bilgisayar kapandı); service_state_at: o duruma ne zaman geçtiği.
    #                Haber vermeden susarsa (15 dakika) "ulaşılamıyor" sorunu açılır (offline).
    # system, version: makinenin işletim sistemi ve servisin sürümü (kurulumda servis gönderir)
    # Aynı hesapta çalışan (active / removal_pending) iki makine aynı adı alamaz: kaldırılmış makinenin adı
    # yeni makineye verilebilir. Bu kural veritabanında değil kodda (api.py, name_taken).
    __tablename__ = "machines"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    secret_hash: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str | None] = mapped_column(Text)
    account_id: Mapped[int | None] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(Text, server_default="active")
    removal_requested_at: Mapped[str | None] = mapped_column(Text)
    removal_warned_at: Mapped[str | None] = mapped_column(Text)
    removed_at: Mapped[str | None] = mapped_column(Text)
    removed_via: Mapped[str | None] = mapped_column(Text)
    removed_by: Mapped[str | None] = mapped_column(Text)
    system: Mapped[str | None] = mapped_column(Text)
    version: Mapped[str | None] = mapped_column(Text)
    service_state: Mapped[str] = mapped_column(Text, server_default="running")
    service_state_at: Mapped[str | None] = mapped_column(Text)


class EnrollCode(Base):
    # Kurulum ve kaldırma kodları. Tek kullanımlık, 24 saat (expires_at: UTC zamanı).
    # purpose: setup (yeni makine kurmak için; name: makinenin adı, boşsa bilgisayarın adı)
    #          remove (bir makineyi kaldırmak için; machine_id: sadece o makineyi kaldırır)
    # İki tür aynı biçimde ama birbirinin yerine geçmez: kurulumda kaldırma kodu, kaldırmada kurulum kodu reddedilir.
    __tablename__ = "enroll_codes"
    code: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer)
    name: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[str] = mapped_column(Text)
    purpose: Mapped[str] = mapped_column(Text, server_default="setup")
    machine_id: Mapped[str | None] = mapped_column(Text)


class Job(Base):
    # Yedekleme işleri. id: işin kalıcı numarası (iş düzenlense de değişmez)
    # schedule: {"type": "daily", "time": "03:00"} gibi
    __tablename__ = "jobs"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    machine_id: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(Text)
    target_type: Mapped[str | None] = mapped_column(Text)
    target: Mapped[str | None] = mapped_column(Text)
    schedule: Mapped[dict | None] = mapped_column(Json)
    mode: Mapped[str | None] = mapped_column(Text, server_default="copy")
    compression: Mapped[str | None] = mapped_column(Text, server_default="none")
    backup_type: Mapped[str | None] = mapped_column(Text, server_default="full")
    cloud_account_id: Mapped[int | None] = mapped_column(Integer)   # hedef bulutsa (pCloud, Drive) hangi bulut hesabına


class CloudAccount(Base):
    # Bulut hesapları (Ayarlar › Cloud accounts): panelden bir kere bağlanır, işler listeden seçer.
    # kind: pcloud / gdrive; name: hesabın e-postası (panelde görünür)
    # secret: token'lar (pCloud: api + access_token; Drive: refresh_token), sunucunun anahtarıyla şifreli
    #         (api/cloud.key; veritabanı ele geçse bile token okunamasın). Panel token'ı hiç görmez;
    #         servis yedek alırken sunucudan ister ve sadece hafızada tutar.
    __tablename__ = "cloud_accounts"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text)
    secret: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str | None] = mapped_column(Text)


class JobChannel(Base):
    # İşlerin bildirim kanalları (bir işin birden çok kanalı, bir kanalın birden çok işi olabilir).
    # channel_id: bildirim sistemindeki kanalın kimliği. İş silinince kanal bağları da silinir (CASCADE).
    __tablename__ = "job_channels"
    job_id: Mapped[int] = mapped_column(Integer, ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    channel_id: Mapped[str] = mapped_column(Text, primary_key=True)


class MachineStatus(Base):
    # Her makinenin son gönderdiği durum (sonuçlar ve ilerleme); makine başına tek satır
    __tablename__ = "machine_status"
    machine_id: Mapped[str] = mapped_column(Text, primary_key=True)
    updated_at: Mapped[str | None] = mapped_column(Text)
    status: Mapped[dict | None] = mapped_column(Json)


class Log(Base):
    # Servislerin gönderdiği log satırları. code + params: cümle değil kod ve değerler
    # (panel cümleyi dil dosyasından kurar: log.copied + {"path": ...}); message: kodu olmayan eski biçim satırlar
    __tablename__ = "logs"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    machine_id: Mapped[str | None] = mapped_column(Text)
    account_id: Mapped[int | None] = mapped_column(Integer)
    time: Mapped[str | None] = mapped_column(Text)
    level: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    code: Mapped[str | None] = mapped_column(Text)
    params: Mapped[dict | None] = mapped_column(Json)


class Problem(Base):
    # Açık sorunlar: her sorun bir kere açılır (bir bildirim), düzelince silinir (bir bildirim).
    # job_id: sorunun ait olduğu iş (makinenin kendisiyle ilgili sorunda 0)
    # service_time: sorunun açıldığı an, servisin saatiyle (servisin durumdaki "updated" zamanı).
    # "Başlayamadı" sorunu, iş bu andan sonra gerçekten başlayınca kapanır (başlama zamanı da servisin saatiyle).
    __tablename__ = "problems"
    machine_id: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    job_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    opened_at: Mapped[str | None] = mapped_column(Text)
    params: Mapped[dict | None] = mapped_column(Json)
    service_time: Mapped[str | None] = mapped_column(Text)


class Run(Base):
    # Biten her çalışma (Genel bakış: zaman çizelgesi ve son 14 gün). 30 günden eskiler silinir.
    # İş silinince çalışmaları da silinir (CASCADE).
    __tablename__ = "runs"
    __table_args__ = (UniqueConstraint("job_id", "finished"), {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    machine_id: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("jobs.id", ondelete="CASCADE"))
    started: Mapped[str | None] = mapped_column(Text)
    finished: Mapped[str | None] = mapped_column(Text)
    files: Mapped[int | None] = mapped_column(Integer)
    failed: Mapped[int | None] = mapped_column(Integer)


class Event(Base):
    # Genel bakıştaki olay akışı: yedekleme başladı/bitti, sorun açıldı/düzeldi, makine eklendi/çıkarıldı,
    # geri yükleme indirildi. 30 günden eskiler silinir.
    # Cümle saklanmaz: olayın türü (kind), işi (job) ve değerleri (params); panel cümleyi dil dosyasından kurar.
    # job: o anki "kaynak -> hedef" yazısı (iş sonradan değişse de olay o anki hâlini gösterir)
    __tablename__ = "events"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int | None] = mapped_column(Integer)
    machine_id: Mapped[str | None] = mapped_column(Text)
    time: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str | None] = mapped_column(Text)
    job: Mapped[str | None] = mapped_column(Text)
    params: Mapped[dict | None] = mapped_column(Json)


class JobHealth(Base):
    # İşlerin en son ne zaman başarılı olduğu ("uzun süredir başarılı olmadı" bildirimi için).
    # İş silinince kaydı da silinir (CASCADE).
    __tablename__ = "job_health"
    job_id: Mapped[int] = mapped_column(Integer, ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    machine_id: Mapped[str | None] = mapped_column(Text)
    first_seen: Mapped[str | None] = mapped_column(Text)
    last_success: Mapped[str | None] = mapped_column(Text)
    last_finished: Mapped[str | None] = mapped_column(Text)
    last_started: Mapped[str | None] = mapped_column(Text)


class RestoreRequest(Base):
    # Geri yükleme istekleri: "list" (işin hedefindeki dosyaları listele) ya da "file" (bir dosyayı getir)
    # status: pending (servis bekleniyor) -> ready (hazır) / error; indirilen dosya: downloaded
    # error: servisin hatası, kod + değerler JSON yazısı olarak (eski kayıtlarda düz yazı olabilir)
    __tablename__ = "restore_requests"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    machine_id: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(Text)
    target: Mapped[str | None] = mapped_column(Text)
    target_type: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str | None] = mapped_column(Text)
    path: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str | None] = mapped_column(Text)
    files: Mapped[list | None] = mapped_column(Json)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str | None] = mapped_column(Text)