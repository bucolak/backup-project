#!/bin/bash
# Linux servisini derler (Windows'taki build.bat'ın karşılığı). Sunucuda, repo klasöründe çalıştırılır:
#   cd /opt/backup-project && sudo bash linux-service/build.sh
# Sonuç: downloads/superbackup-linux.tar.gz (Linux kurulumu install.sh bunu indirir).
#
# - Servis Nuitka ile derlenir: makineye .py dosyası gitmez, hedef türleri (targets) programın içinde.
# - Derleme Docker içinde, bilerek eski bir Linux'ta (Debian 11) yapılır: derlenmiş program derlendiği sistemin temel
#   kütüphanesini (glibc) ister; eski sistemde derlenen program yeni sistemlerde de çalışır, tersi olmaz.
#   (Debian 11 ile derlenen program: Ubuntu 20.04+, Debian 11+, Linux Mint 20+, Rocky/RHEL 9+ ...)
# - Docker'daki geçici Linux iş bitince silinir; repodaki dosyalara dokunulmaz (kopyası üzerinde çalışılır).
# Gereken: Docker (bir kez: sudo apt install docker.io). İlk derleme uzun sürer (10-20 dakika).
set -euo pipefail

fail() { echo "Error: $*" >&2; exit 1; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE="python:3.12-slim-bullseye"        # Debian 11 + Python 3.12
OUTPUT="$ROOT/downloads/superbackup-linux.tar.gz"

[ "$(id -u)" -eq 0 ] || fail "run it with sudo: sudo bash linux-service/build.sh"
command -v docker >/dev/null || fail "Docker not found. Install it once: sudo apt install docker.io"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

echo "[1/3] Building the service in Docker ($IMAGE; the first build takes a while)..."
docker run --rm -v "$ROOT/linux-service:/src:ro" -v "$WORK:/out" "$IMAGE" bash -euc '
    apt-get update -qq >/dev/null
    apt-get install -y -qq gcc patchelf >/dev/null
    pip install -q --root-user-action=ignore nuitka ordered-set -r /src/requirements.txt
    cp -r /src /build
    cd /build
    # Hedef türlerinin listesi (derlenmiş servis klasöre bakamaz): klasörlere bakılıp targets/__init__.py yazılır
    python make_target_list.py
    python -m nuitka --standalone --assume-yes-for-downloads \
        --output-dir=/tmp/nuitka --output-filename=superbackup-service \
        --include-package=targets \
        service.py
    tar -czf /out/superbackup-linux.tar.gz -C /tmp/nuitka/service.dist .
'

echo "[2/3] Copying to downloads/..."
mkdir -p "$ROOT/downloads"
cp "$WORK/superbackup-linux.tar.gz" "$OUTPUT"
# API'yi çalıştıran kullanıcı (downloads klasörünün sahibi) okuyabilsin
chown --reference="$ROOT/downloads" "$OUTPUT"

echo "[3/3] Done: $OUTPUT ($(du -h "$OUTPUT" | cut -f1))"
echo "New Linux installs and updates (the install command from the panel) now get this version."