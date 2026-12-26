"""Şifreli bir yedeğin şifresini gösterir: panel çalışmıyorsa (ya da veritabanı kaybolduysa) yedeği 7-Zip ile elle
açmak için. API bilgisayarında, api klasöründe çalıştırılır (sunucunun gizli anahtarı backup_key.pem gerekir):

    sudo -u backupapp ../venv/bin/python show_backup_password.py <.bykup-key-... dosyası> [...]

Şifreli her yedeğin tarih klasöründe ".bykup-key-<numara>" dosyası durur: içinde o yedeğin şifresi, sunucunun açık
anahtarıyla kilitli. Bu betik kilidi açar. Dosyayı hedeften (disk, pCloud, Drive) sunucuya kopyalayıp verin.
"""
import json
import sys

import api


def main():
    if len(sys.argv) < 2:
        print("Usage: python show_backup_password.py <.bykup-key file> [...]")
        sys.exit(1)
    for path in sys.argv[1:]:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            print("%s  ->  %s" % (path, api.open_sealed(data["sealed"])))
        except Exception as error:
            print("%s  ->  could not open: %s" % (path, error))


if __name__ == "__main__":
    main()
