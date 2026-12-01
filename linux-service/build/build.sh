#!/bin/bash
# Linux servisini derler: superbackup-linux.tar.gz (sunucuda downloads/ klasörüne konur, install.sh indirir).
# build-linux.bat bunu Docker'da eski bir Linux'un (manylinux2014: CentOS 7, glibc 2.17) içinde çalıştırır:
# eski Linux'ta derlenen program yeni Linux'larda da çalışır (Ubuntu, Debian, RHEL, ... hangisi olursa).
# Program Nuitka ile C'ye çevrilip derlenir: makineye .py dosyası gitmez, Python kurulu olması gerekmez.
set -euo pipefail
cd "$(dirname "$0")/.."   # linux-service/

PY=${PY:-/opt/python/cp312-cp312/bin/python}   # manylinux'taki Python 3.12
"$PY" -m pip install -q --upgrade pip
"$PY" -m pip install -q nuitka ordered-set zstandard patchelf -r requirements.txt
export PATH="$(dirname "$PY"):$PATH"   # patchelf (Nuitka'nın programı paketlerken kullandığı araç)

rm -rf build/out
"$PY" -m nuitka --standalone --assume-yes-for-downloads --static-libpython=auto \
    --output-dir=build/out --output-filename=superbackup-service \
    --include-package=targets \
    --include-package-data=googleapiclient --include-package-data=certifi \
    service.py

tar -czf build/superbackup-linux.tar.gz -C build/out/service.dist .
echo "Ready: linux-service/build/superbackup-linux.tar.gz"