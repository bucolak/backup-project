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

from sqlalchemy import JSON, ForeignKey, Index, Integer, Text, UniqueConstraint, create_engine, event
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
    # İki adımlı giriş (doğrulama uygulaması): anahtar cloud.key ile şifreli; doluysa girişte uygulamanın kodu sorulur
    totp_secret: Mapped[str | None] = mapped_column(Text)
    totp_pending: Mapped[str | None] = mapped_column(Text)      # kurulurken, ilk kod doğrulanana kadar
    totp_enabled_at: Mapped[str | None] = mapped_column(Text)
    totp_last_step: Mapped[int | None] = mapped_column(Integer)  # en son kullanılan kodun zaman dilimi (tekrar kullanılmaz)
    recovery_codes: Mapped[str | None] = mapped_column(Text)     # tek kullanımlık kurtarma kodlarının hash'leri (JSON)


class LoginSession(Base):
    # Panel oturumları. Tarayıcıdaki çerezde rastgele anahtarın kendisi, burada sadece SHA-256 hash'i durur
    # (veritabanı ele geçse bile oturum çalınamaz). 7 gün kullanılmayan oturum kapanır.
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"))
    created_at: Mapped[str | None] = mapped_column(Text)
    last_seen: Mapped[str] = mapped_column(Text)
    confirmed_at: Mapped[str | None] = mapped_column(Text)   # şifre en son ne zaman onaylandı (kritik işlemler için)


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
    # account_id: makinenin bağlı olduğu hesap (hesaptan çıkarılınca boş).
    # removal_requested_at: panelden kaldırılma zamanı. Doluysa servis kendini makineden kaldırır (POST /status cevabı),
    #   sonra /machine/removed ile haber verir ve makine hesaptan çıkar. Hesaptan çıktıktan sonra da dolu kalır:
    #   "yine de panelden kaldır" denmiş makine bir gün açılırsa yine kendini kaldırsın.
    # removal_warned_at: kaldırma 24 saattir bekliyor (sorun açıldı, bildirim gitti; panelde kırmızı)
    # removed_account_id / removed_at / removed_how: makine hesaptan çıkınca panelin "Removed machines" listesi için
    #   hangi hesaptan, ne zaman, nasıl çıktığı: removed (panelden) / tray, apps, command (makinede kaldırma koduyla:
    #   tepsi ikonu, Windows Uygulamalar, Linux komutu; eski kayıtlarda uninstalled) / forced (kodsuz) / forgotten. 45 gün sonra ya da
    #   panelden "şimdi sil" denince makine logları ve geçmişiyle tamamen silinir; "forgotten" makinenin kaydı kalır,
    #   sadece removed_account_id boşalır (api.purge_machine).
    # Aynı hesapta iki makine aynı adı alamaz; farklı hesaplar aynı adı kullanabilir.
    __tablename__ = "machines"
    __table_args__ = (UniqueConstraint("account_id", "name"),)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    secret_hash: Mapped[str] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str | None] = mapped_column(Text)
    account_id: Mapped[int | None] = mapped_column(Integer)
    removal_requested_at: Mapped[str | None] = mapped_column(Text)
    removal_warned_at: Mapped[str | None] = mapped_column(Text)
    removed_account_id: Mapped[int | None] = mapped_column(Integer)
    removed_at: Mapped[str | None] = mapped_column(Text)
    removed_how: Mapped[str | None] = mapped_column(Text)
    # shutdown_at: bilgisayar normal kapatıldı (servis kapanırken haber verdi; panelde "Shut down"). Servis tekrar
    #   durum gönderince boşalır.
    shutdown_at: Mapped[str | None] = mapped_column(Text)


class EnrollCode(Base):
    # Kurulum kodları: panelde makine başına bir kod oluşturulur, kurulumda girilir. Tek kullanımlık:
    # makine kaydolunca silinir. expires_at: UTC zamanı (24 saat). name: makinenin adı (boşsa bilgisayarın adı)
    __tablename__ = "enroll_codes"
    code: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer)
    name: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[str] = mapped_column(Text)


class RemovalCode(Base):
    # Kaldırma kodları: servisi makinede elle kaldırmak (Windows: Uygulamalar; Linux: install.sh --uninstall) için
    # panelden alınır. Makine başına bir kod (yenisi alınınca eskisi silinir); tek kullanımlık, 24 saat geçerli.
    # expires_at: UTC zamanı. Panelden kaldırmada (çöp kutusu) kod gerekmez.
    __tablename__ = "removal_codes"
    code: Mapped[str] = mapped_column(Text, primary_key=True)
    machine_id: Mapped[str] = mapped_column(Text, ForeignKey("machines.id", ondelete="CASCADE"))
    created_at: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[str] = mapped_column(Text)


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
    # keep: son kaç yedek saklansın (boş: hepsi). Fazlası en eskiden başlayarak silinir; silinmeden önce kalan
    # yedeklerin ihtiyaç duyduğu dosyalar bir sonraki yedeğin klasörüne taşınır. Taşı işlerinde hep boş.
    keep: Mapped[int | None] = mapped_column(Integer)
    # recycle_free_gb: geri dönüşüm klasörü (sadece Taşı + yerel hedef). Boş: kapalı (taşınan dosya kaynaktan silinir).
    # Sayı: taşınan dosyalar açık haliyle hedefteki _bykup_recycle/<tarih>/ altına taşınır; diskte boş yer bu kadar
    # GB'ın altına düşünce oradaki en eski dosyalar silinir (yedeklere dokunulmaz)
    recycle_free_gb: Mapped[int | None] = mapped_column(Integer)
    # encrypt: yedekler şifreli 7z (AES-256) olur; her yedeğin şifresi ayrı, kilitli hali backup_keys'te
    encrypt: Mapped[int | None] = mapped_column(Integer)
    # dated: 0 = tarihsiz yedek (yedekler doğrudan hedefte, eski sürümler adında tarihle); boş ya da 1 = tarih klasörü
    dated: Mapped[int | None] = mapped_column(Integer)


class CatalogRun(Base):
    # Katalog: her yedekten sonra kaynaktaki dosyalarda ne değişti. Geri yükle'deki "o tarihteki hali" görünümü bu
    # kayıtları sırayla uygulayarak kaynağın o andaki halini bulur (hedefe ek dosya koymadan).
    # folder: o çalışmanın hedefteki tarih klasörü (2026-12-07_02-00-00)
    # changed: {kaynağa göre yol: [kopyanın durduğu tarih klasörü, zip'li mi, boyut, değişme zamanı]} (yeni/değişen)
    # deleted: [kaynağa göre yol] (kaynaktan silinenler; Taşı işlerinde boş: taşınan dosya silinmiş sayılmaz)
    # incomplete: yarım kalan yedek (servis yedek sürerken durdu, devam edilmeden yerine yeni yedek başladı):
    #   {"done": kopyalanan dosya, "total": kopyalanacak dosya, "started": başlama zamanı}; tamamlanan yedekte boş.
    #   Geri yükle'de "Incomplete" olarak görünür; kopyalanmayan dosyalar önceki yedeklerden gelir.
    # İş silinince ya da kaynağı/hedefi değişince silinir. Hedefteki klasörler durdukça tutulur (süreyle silinmez).
    __tablename__ = "catalog_runs"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(Integer, ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    folder: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    changed: Mapped[dict | None] = mapped_column(Json)
    deleted: Mapped[list | None] = mapped_column(Json)
    incomplete: Mapped[dict | None] = mapped_column(Json)


class JobArchive(Base):
    # Silinen işin ya da kaynağı/hedefi değişen işin eski yedekleri: hedefte durmaya devam eder, Geri yükle'de
    # "(silinmiş iş)" / "(eski ayar)" olarak görünür ve oradan silinebilir. Otomatik silinmez.
    # reason: deleted (iş silindi) / changed (kaynağı, hedefi ya da makinesi değişti)
    # runs: işin katalog kayıtları olduğu gibi [{id, folder, changed, deleted}] (yenisi eklenmez)
    # delete_request_id: yedekleri silme isteği (servis hedefteki klasörleri silince arşiv de silinir)
    __tablename__ = "job_archives"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), index=True)
    machine_id: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    target_type: Mapped[str] = mapped_column(Text)
    target: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    archived_at: Mapped[str] = mapped_column(Text)
    runs: Mapped[list | None] = mapped_column(Json)
    delete_request_id: Mapped[int | None] = mapped_column(Integer)


class CloudAccount(Base):
    # Şirketlerin bulut hesapları (pCloud, Google Drive): her şirketin her türden bir hesabı olur. Şimdilik sunucuda
    # add_cloud.py ile eklenir (v2'de admin hesabından panelle).
    # kind: hedef türü (targets.json'da "cloud_account": true olanlar); name: bulut hesabının e-postası (bilgi için)
    # secret: token dosyasının içeriği, sunucunun anahtarıyla şifreli (cloud.py; anahtar api/cloud.key, Git'e girmez).
    #         Veritabanı ele geçse bile token okunamaz. Servis yedek alacağı zaman sunucudan ister, sadece hafızada tutar.
    __tablename__ = "cloud_accounts"
    __table_args__ = (UniqueConstraint("account_id", "kind"), {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"))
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


class ChannelCheck(Base):
    # Bildirim kanalının onayı: kanal eklenince (ya da adresi değişince) adrese 6 haneli kod gider; kod panele girilince
    # verified_at dolar. Onaylanmamış kanala bildirim gitmez. type/address: kodun gönderildiği adres (değişirse onay
    # sıfırlanır). Kodun kendisi değil hash'i durur.
    __tablename__ = "channel_checks"
    channel_id: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"))
    type: Mapped[str | None] = mapped_column(Text)
    address: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[str | None] = mapped_column(Text)
    code_hash: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class NotificationRule(Base):
    # Hesabın genel bildirim kuralları (Ayarlar > Notifications). Her satır bir kural:
    #   general: makine olayları ve kendi kanalı seçilmemiş işlerin bildirimleri bu kanallara gider
    #   weekly_report: haftalık rapor; settings = {"weekday": 0-6 (pazartesi 0), "time": "09:00", "last_sent": zaman}
    # channel_ids: bildirim sistemindeki kanalların kimlikleri. Yeni bir kural türü yeni bir satırdır.
    __tablename__ = "notification_rules"
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    channel_ids: Mapped[list | None] = mapped_column(Json)
    settings: Mapped[dict | None] = mapped_column(Json)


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
    __table_args__ = (Index("ix_logs_account_time", "account_id", "time"), {"sqlite_autoincrement": True})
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
    __table_args__ = (UniqueConstraint("job_id", "finished"), Index("ix_runs_machine_finished", "machine_id", "finished"),
                      {"sqlite_autoincrement": True})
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
    __table_args__ = (Index("ix_events_account_time", "account_id", "time"), {"sqlite_autoincrement": True})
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


class BackupKey(Base):
    # Şifreli yedeklerin şifreleri: servis her yedek (tarih klasörü) için rastgele bir şifre üretir, sunucunun açık
    # anahtarıyla kilitleyip (sealed) buraya gönderir. Kilidi sadece api/backup_key.pem açar (geri yüklemede ve
    # panelde "şifreyi göster"de). id: arşivlerin salt alanındaki numara (dosya başka klasöre taşınsa da bulunur).
    __tablename__ = "backup_keys"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    machine_id: Mapped[str] = mapped_column(Text, index=True)
    target_type: Mapped[str] = mapped_column(Text)
    target: Mapped[str] = mapped_column(Text)
    folder: Mapped[str] = mapped_column(Text)
    sealed: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)


class WatchState(Base):
    # Silinme izleyicisi (watcher.py): her şirketin her bulut hesabı için. cursor: bulutun değişiklik akışında kalınan
    # yer (pCloud diffid, Drive sayfa işareti); status: ok / error; checked_at: buluta en son ne zaman bakıldı
    # (panelde "canlı izleniyor · son kontrol"); full_at: en son tam karşılaştırma
    __tablename__ = "watch_states"
    account_id: Mapped[int] = mapped_column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    cursor: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    checked_at: Mapped[str | None] = mapped_column(Text)
    full_at: Mapped[str | None] = mapped_column(Text)


class ExpectedDeletion(Base):
    # Sistemin kendi yapacağı silmeler: saklama kuralının en eski yedeği, panelden silinen iş ya da arşiv yedekleri.
    # İzleyici bu tarih klasörlerindeki silmeleri alarm saymaz (24 saat geçerli).
    __tablename__ = "expected_deletions"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    machine_id: Mapped[str] = mapped_column(Text)
    target_type: Mapped[str] = mapped_column(Text)
    target: Mapped[str] = mapped_column(Text)
    folder: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)


class DeletedCopy(Base):
    # Panelin dışından silinen yedek dosyaları (path: hedefin içindeki yol, tarih klasörüyle). "Bilerek sildim"
    # denince katalogdan da çıkar; dosya geri gelirse (çöp kutusundan) kalkar. job_id: işin numarası (arşivse 0).
    __tablename__ = "deleted_copies"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    machine_id: Mapped[str] = mapped_column(Text, index=True)
    job_id: Mapped[int] = mapped_column(Integer)
    target_type: Mapped[str] = mapped_column(Text)
    target: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(Text)
    deleted_at: Mapped[str] = mapped_column(Text)


class Operator(Base):
    # Yönetim paneli hesapları (sistemin sahibi): hiçbir şirkete bağlı değil, panelden açılmaz; sunucuda
    # create_admin.py ile açılır. Şifre PBKDF2 hash'i, iki adımlı giriş (TOTP) her zaman açık (anahtar cloud.key ile
    # şifreli). Yönetim paneli sadece sunucunun içinden (SSH tüneli) açılır: admin_gate'e bak.
    __tablename__ = "operators"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(Text, unique=True)
    salt: Mapped[str] = mapped_column(Text)
    iterations: Mapped[int] = mapped_column(Integer)
    hash: Mapped[str] = mapped_column(Text)
    totp_secret: Mapped[str] = mapped_column(Text)
    totp_last_step: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(Text)
    last_login_at: Mapped[str | None] = mapped_column(Text)


class OperatorSession(Base):
    # Yönetim paneli oturumları: çerezde anahtarın kendisi, burada hash'i. 30 dakika kullanılmayan oturum kapanır.
    __tablename__ = "operator_sessions"
    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    operator_id: Mapped[int] = mapped_column(Integer, ForeignKey("operators.id", ondelete="CASCADE"))
    created_at: Mapped[str] = mapped_column(Text)
    last_seen: Mapped[str] = mapped_column(Text)


class AuditEntry(Base):
    # "Kim ne yaptı": girişler, ayar değişiklikleri ve riskli işlemler. 1 yıldan eskiler silinir.
    # account_id: hangi şirketin hesabı (yönetim panelindeki işlemlerde boş, operator dolu).
    # actor: o anki kullanıcı adı (hesap sonradan silinse ya da adı değişse de kayıt o anki hâlini gösterir).
    # action: ne olduğu (dil dosyasında audit.<action>), params: ayrıntılar (iş, makine adı ...), ip: nereden.
    # risky: geri alınamayan ya da güvenliği etkileyen işlem (yönetim panelinde kırmızı).
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_time", "time"), Index("ix_audit_account_time", "account_id", "time"),
                      {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    time: Mapped[str] = mapped_column(Text)
    account_id: Mapped[int | None] = mapped_column(Integer)
    operator: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    params: Mapped[dict | None] = mapped_column(Json)
    ip: Mapped[str | None] = mapped_column(Text)
    risky: Mapped[int] = mapped_column(Integer, default=0)
