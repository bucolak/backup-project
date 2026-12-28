"""Servis sürümlerinin imzası (otomatik güncelleme için).

Servisler yeni sürümü sunucudan kendileri indirip kurar. Sunucu ele geçirilirse zararlı bir "yeni sürüm" bütün
makinelere gitmesin diye her paket imzalanır: gizli anahtar sadece derlemeyi yapan bilgisayarda durur (sunucuda
DEĞİL), servisin içinde açık anahtar vardır. Servis imzası tutmayan paketi kurmaz.

Komutlar (repo klasöründe):
  python tools/release_sign.py keygen
      Bir kez: anahtar çiftini oluşturur. Gizli anahtar: <ev klasörü>/bykup-release/release_key.pem (bir yedeğini
      USB'de sakla; kaybolursa yeni sürümler imzalanamaz, makinelere bir kez elle kurulum gerekir). Açık anahtar iki
      servisin service.py'sine (RELEASE_PUBLIC_KEY) yazılır: commit'lenir.
  python tools/release_sign.py sign <windows|linux> <paket> <service.py> [--key <gizli anahtar>]
      Paketin yanına <paket>.sig.json yazar (sürüm service.py'deki VERSION'dan). build.bat ve build.sh kendisi çağırır.
  python tools/release_sign.py verify <paket> <service.py>
      İmzayı service.py'deki açık anahtarla kontrol eder (deneme için).
  python tools/release_sign.py version <service.py>
      service.py'deki sürümü yazar (build.bat kullanır).
"""
import base64
import hashlib
import json
import os
import re
import sys


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVICES = [os.path.join(ROOT, "linux-service", "service.py"), os.path.join(ROOT, "windows-service", "service", "service.py")]
DEFAULT_KEY = os.path.join(os.path.expanduser("~"), "bykup-release", "release_key.pem")
KEY_LINE = re.compile(r'^RELEASE_PUBLIC_KEY = ".*?"', re.M)
VERSION_LINE = re.compile(r'^VERSION = "([0-9]+(?:\.[0-9]+)*)"', re.M)


def message(os_name, version, sha256):
    # İmzalanan metin: işletim sistemi, sürüm ve paketin özeti. Servis aynısını kurup imzayı kontrol eder.
    return ("BYKUP-RELEASE-1\n%s\n%s\n%s\n" % (os_name, version, sha256)).encode("utf-8")


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_version(service_py):
    with open(service_py, encoding="utf-8") as f:
        match = VERSION_LINE.search(f.read())
    if not match:
        sys.exit("VERSION not found in " + service_py)
    return match.group(1)


def read_public_key(service_py):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    with open(service_py, encoding="utf-8") as f:
        match = re.search(r'^RELEASE_PUBLIC_KEY = "(.*?)"', f.read(), re.M)
    if not match or not match.group(1):
        sys.exit("RELEASE_PUBLIC_KEY is empty in " + service_py + " (run: python tools/release_sign.py keygen)")
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(match.group(1)))


def keygen():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if os.path.exists(DEFAULT_KEY):
        sys.exit("A key already exists: " + DEFAULT_KEY + "\nNot overwritten (machines trust that key).")
    os.makedirs(os.path.dirname(DEFAULT_KEY), exist_ok=True)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(DEFAULT_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    public = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,
                                                            serialization.PublicFormat.Raw)).decode("ascii")
    for path in SERVICES:
        with open(path, encoding="utf-8", newline="") as f:
            text = f.read()
        if not KEY_LINE.search(text):
            sys.exit("RELEASE_PUBLIC_KEY line not found in " + path)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(KEY_LINE.sub('RELEASE_PUBLIC_KEY = "%s"' % public, text, count=1))
    print("Private key: " + DEFAULT_KEY)
    print("  Keep a copy on a USB stick. Never put it on the server or in Git.")
    print("  For the Linux build, copy it to the same place on the build VM (~/bykup-release/release_key.pem).")
    print("Public key written to both service.py files. Commit them, then build.")


def sign(os_name, package, service_py, key_path):
    from cryptography.hazmat.primitives import serialization
    if os_name not in ("windows", "linux"):
        sys.exit("os must be windows or linux")
    if not os.path.exists(key_path):
        print("WARNING: release key not found (%s): %s is NOT signed. Machines will not update to it by themselves."
              % (key_path, os.path.basename(package)))
        sys.exit(2)
    with open(key_path, "rb") as f:
        key = serialization.load_pem_private_key(f.read(), password=None)
    version = read_version(service_py)
    sha256 = file_sha256(package)
    signature = base64.b64encode(key.sign(message(os_name, version, sha256))).decode("ascii")
    out = package + ".sig.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"os": os_name, "version": version, "file": os.path.basename(package), "sha256": sha256,
                   "signature": signature}, f, indent=2)
    print("Signed: %s (version %s)" % (out, version))


def verify(package, service_py):
    from cryptography.exceptions import InvalidSignature
    with open(package + ".sig.json", encoding="utf-8") as f:
        info = json.load(f)
    if file_sha256(package) != info["sha256"]:
        sys.exit("FAIL: the package does not match the signature file")
    try:
        read_public_key(service_py).verify(base64.b64decode(info["signature"]),
                                           message(info["os"], info["version"], info["sha256"]))
    except InvalidSignature:
        sys.exit("FAIL: the signature is not valid for this key")
    print("OK: %s %s, signature valid" % (info["os"], info["version"]))


def main(args):
    if args[:1] == ["keygen"]:
        keygen()
    elif args[:1] == ["sign"] and len(args) in (4, 6):
        key = args[5] if len(args) == 6 and args[4] == "--key" else DEFAULT_KEY
        sign(args[1], args[2], args[3], key)
    elif args[:1] == ["verify"] and len(args) == 3:
        verify(args[1], args[2])
    elif args[:1] == ["version"] and len(args) == 2:
        print(read_version(args[1]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
