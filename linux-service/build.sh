#!/bin/bash
# Linux servisini derler (Windows'taki build.bat'ın karşılığı). Sunucuda, repo klasöründe çalıştırılır:
#   cd /opt/backup-project && sudo bash linux-service/build.sh
# Sonuç: downloads/superbackup-linux.tar.gz (Linux kurulumu install.sh bunu indirir) ve imzası
# superbackup-linux.tar.gz.sig.json (otomatik güncelleme; gizli anahtar: ~/bykup-release/release_key.pem, başka yerdeyse
# RELEASE_KEY=/yol/release_key.pem). Anahtar yoksa paket imzasız olur: makineler kendiliğinden güncellenmez.
# Sürüm: linux-service/service.py'deki VERSION. Yeni sürümde önce onu artır (eski sürüme güncelleme yapılmaz).
#
# - Servis Nuitka ile derlenir: makineye .py dosyası gitmez, hedef türleri (targets) programın içinde.
# - Derleme Docker içinde, bilerek eski bir Linux'ta (Debian 11) yapılır: derlenmiş program derlendiği sistemin temel
#   kütüphanesini (glibc) ister; eski sistemde derlenen program yeni sistemlerde de çalışır, tersi olmaz.
#   (Debian 11 ile derlenen program: Ubuntu 20.04+, Debian 11+, Linux Mint 20+, Rocky/RHEL 9+ ...)
# - Docker'daki geçici Linux iş bitince silinir; repodaki dosyalara dokunulmaz (kopyası üzerinde çalışılır).
# Gereken: Docker (bir kez: sudo apt install docker.io). Derleme uzun sürer (30-60 dakika): bağlantı koparsa
# yarıda kalmasın diye tmux içinde çalıştır (tmux new -s build; kopunca tmux attach -t build).
set -euo pipefail

fail() { echo "Error: $*" >&2; exit 1; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# Debian 11 + Python 3.12, derleyici (gcc) içinde. Debian 11'in paket sunucuları arşive taşındığı için apt
# kullanılmaz: gereken her şey imajda ya da pip'ten (patchelf de pip paketi olarak) gelir.
IMAGE="python:3.12-bullseye"
OUTPUT="$ROOT/downloads/superbackup-linux.tar.gz"

[ "$(id -u)" -eq 0 ] || fail "run it with sudo: sudo bash linux-service/build.sh"
command -v docker >/dev/null || fail "Docker not found. Install it once: sudo apt install docker.io"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
# İmza anahtarı: sudo ile çalışırken asıl kullanıcının ev klasöründe aranır
KEY="${RELEASE_KEY:-$(getent passwd "${SUDO_USER:-root}" | cut -d: -f6)/bykup-release/release_key.pem}"
mkdir -p "$WORK/key"
[ -f "$KEY" ] && cp "$KEY" "$WORK/key/release_key.pem"

echo "[1/3] Building the service in Docker ($IMAGE; the first build takes a while)..."
docker run --rm -v "$ROOT/linux-service:/src:ro" -v "$ROOT/tools:/tools:ro" -v "$WORK:/out" "$IMAGE" bash -euc '
    pip install -q --root-user-action=ignore nuitka ordered-set patchelf -r /src/requirements.txt
    cp -r /src /build
    cd /build
    # Hedef türlerinin listesi (derlenmiş servis klasöre bakamaz): klasörlere bakılıp targets/__init__.py yazılır
    python make_target_list.py
    # --low-memory --jobs=1: dosyalar tek tek derlenir (sunucunun belleği az; aynı anda derlenince yetmiyor)
    # pyasn1_modules: Google kütüphanesinin sadece "rsa" paketiyle imza atarken kullandığı çok büyük bir modül; servis
    # kullanmıyor (Drive için cryptography kullanılıyor), derlemesi tek başına çok RAM istiyor: programa alınmaz
    python -m nuitka --standalone --assume-yes-for-downloads --low-memory --jobs=1 \
        --nofollow-import-to=pyasn1_modules \
        --output-dir=/tmp/nuitka --output-filename=superbackup-service \
        --include-package=targets --include-module=local_watch \
        service.py
    # install.sh pakete girer: otomatik güncellemede servis onu imzalı paketten çıkarıp çalıştırır
    cp /src/install.sh /tmp/nuitka/service.dist/install.sh
    tar -czf /out/superbackup-linux.tar.gz -C /tmp/nuitka/service.dist .
    python /tools/release_sign.py sign linux /out/superbackup-linux.tar.gz /src/service.py --key /out/key/release_key.pem || true
    rm -rf /out/key
'

echo "[2/3] Copying to downloads/..."
mkdir -p "$ROOT/downloads"
cp "$WORK/superbackup-linux.tar.gz" "$OUTPUT"
rm -f "$OUTPUT.sig.json"
[ -f "$WORK/superbackup-linux.tar.gz.sig.json" ] && cp "$WORK/superbackup-linux.tar.gz.sig.json" "$OUTPUT.sig.json"
# API'yi çalıştıran kullanıcı (downloads klasörünün sahibi) okuyabilsin
chown --reference="$ROOT/downloads" "$OUTPUT"
[ -f "$OUTPUT.sig.json" ] && chown --reference="$ROOT/downloads" "$OUTPUT.sig.json"

echo "[3/3] Done: $OUTPUT ($(du -h "$OUTPUT" | cut -f1))"
if [ -f "$OUTPUT.sig.json" ]; then
    echo "Signed: $OUTPUT.sig.json. Copy both files to the server's downloads/ folder: machines update by themselves."
else
    echo "NOT signed (no key at $KEY): machines will not update to this version by themselves."
fi
echo "New Linux installs and updates (the install command from the panel) now get this version."