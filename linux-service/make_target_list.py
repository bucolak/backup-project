"""build.sh derlemeden önce (Docker içinde, repo kopyasında) çalıştırır: targets/ klasöründeki hedef türlerini (her
tür kendi klasöründe, aynı adlı dosyasıyla: local/local.py ...) bulup targets/__init__.py'deki listeye yazar.
Derlenmiş servis türleri klasöre bakarak bulamaz; bu liste sayesinde yeni tür eklenince elle bir şey yazmak gerekmez."""
import os

TARGETS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "targets")

types = sorted(name for name in os.listdir(TARGETS_DIR)
               if not name.startswith("_") and os.path.isfile(os.path.join(TARGETS_DIR, name, name + ".py")))
with open(os.path.join(TARGETS_DIR, "__init__.py"), "w", encoding="utf-8", newline="\n") as f:
    f.write('"""Hedef türleri: her tür kendi klasöründe, aynı adlı dosyasıyla (local/local.py ...).\n'
            'Bu listeyi build.sh (make_target_list.py) derlemeden önce klasörlere bakıp yazar; elle değiştirme.\n'
            '"""\n')
    f.write("TYPES = %r\n" % types)
print("Target types: " + ", ".join(types))