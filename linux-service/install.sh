#!/bin/bash
# Linux kurulumu: yedekleme servisini kurar (ya da günceller) ve makineyi hesaba ekler.
# Paneldeki Ayarlar > Makineler > Makine ekle bölümünden kopyalanan komutla çalışır:
#   curl -fsSL https://<sunucu>/install.sh | sudo bash -s <kurulum kodu>
# Kod verilmeden çalıştırılırsa sadece güncelleme yapar (servis zaten kuruluysa): dosyalar yenilenir,
# makinenin kimliği (machine.json) ve ayarları korunur.
# Bu dosyayı API sunar; __API_URL__ yerine API kendi adresini yazar.
set -euo pipefail

# Her şey main içinde: betik curl ile borudan (pipe) okunurken, alt komutlar betiğin geri kalanını
# yanlışlıkla okumasın diye bash önce bütün fonksiyonu okur, sonra çalıştırır.

fail() { echo "Hata: $*" >&2; exit 1; }

main() {
    API_URL="__API_URL__"
    INSTALL_DIR="/opt/backup-service"
    SERVICE="backup-service"
    CODE="${1:-}"

    [ "$(id -u)" -eq 0 ] || fail "root olarak çalıştırılmalı (komutun başında sudo var mı?)"
    command -v curl >/dev/null || fail "curl bulunamadı"
    command -v python3 >/dev/null || fail "python3 bulunamadı (Debian/Ubuntu: sudo apt install python3)"

    # Kod sadece harf, rakam ve tire olabilir (JSON'a güvenle yazılsın)
    CODE=$(echo "$CODE" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9-')

    if [ -z "$CODE" ]; then
        [ -f "$INSTALL_DIR/machine.json" ] || fail "kurulum kodu gerekli. Komutu paneldeki Makine ekle bölümünden kopyala."
        echo "Kod verilmedi: kurulu servis güncelleniyor."
    else
        # 1. Önce kod kontrolü: yanlışsa hiçbir şey kurulmaz
        printf "Kurulum kodu kontrol ediliyor... "
        ANSWER=$(curl -sS -X POST "$API_URL/machines/enroll/check" -H "Content-Type: application/json" \
                 -d "{\"code\": \"$CODE\"}" -w "\n%{http_code}") || fail "sunucuya ulaşılamadı: $API_URL"
        STATUS=$(echo "$ANSWER" | tail -n 1)
        if [ "$STATUS" = "429" ]; then
            echo "çok fazla yanlış deneme"; fail "10 dakika sonra tekrar dene."
        elif [ "$STATUS" != "200" ]; then
            echo "geçersiz kod"; fail "kod yanlış, süresi dolmuş ya da kullanılmış. Panelden yeni kod oluştur. Hiçbir şey kurulmadı."
        fi
        COMPANY=$(echo "$ANSWER" | head -n 1 | python3 -c 'import json, sys; print(json.load(sys.stdin)["company"])')
        echo "tamam ($COMPANY)"
    fi

    # 2. Python sanal ortamı (venv) için gerekli paket: Debian/Ubuntu'da ayrı kurulur
    if ! python3 -m venv --help >/dev/null 2>&1 || ! python3 -c "import ensurepip" >/dev/null 2>&1; then
        if command -v apt-get >/dev/null; then
            echo "python3-venv kuruluyor..."
            apt-get install -y -qq python3-venv </dev/null >/dev/null
        else
            fail "python3 venv modülü yok; dağıtımının paket yöneticisiyle kur (python3-venv)"
        fi
    fi

    # 3. Servis dosyaları: sunucudan indirilip kurulum klasörüne açılır (makineye özel dosyalara dokunulmaz)
    echo "Servis indiriliyor..."
    mkdir -p "$INSTALL_DIR"
    chmod 700 "$INSTALL_DIR"   # makinenin gizli anahtarı (machine.json) burada: sadece root okuyabilsin
    curl -fsSL "$API_URL/downloads/linux-service.tar.gz" | tar -xz -C "$INSTALL_DIR"
    printf '{\n  "api_url": "%s"\n}\n' "$API_URL" > "$INSTALL_DIR/server.json"

    echo "Python paketleri kuruluyor (ilk kurulumda biraz sürebilir)..."
    [ -x "$INSTALL_DIR/venv/bin/python" ] || python3 -m venv "$INSTALL_DIR/venv"
    "$INSTALL_DIR/venv/bin/pip" install -q --upgrade pip >/dev/null
    "$INSTALL_DIR/venv/bin/pip" install -q -r "$INSTALL_DIR/requirements.txt"

    # 4. Kod verildiyse makine bu kodla yeni kimlik alacak: eski kimlik (varsa) kenara alınır
    if [ -n "$CODE" ]; then
        [ -f "$INSTALL_DIR/machine.json" ] && mv "$INSTALL_DIR/machine.json" "$INSTALL_DIR/machine.json.old"
        printf '{"code": "%s"}\n' "$CODE" > "$INSTALL_DIR/enroll.json"
        chmod 600 "$INSTALL_DIR/enroll.json"
    fi

    # 5. systemd servisi: root olarak çalışır (her klasörü okuyabilsin), çökerse 10 saniye sonra yeniden başlar
    cat > "/etc/systemd/system/$SERVICE.service" <<UNIT
[Unit]
Description=Yedekleme servisi
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR
ExecStart=$INSTALL_DIR/venv/bin/python -u $INSTALL_DIR/service.py
Restart=on-failure
RestartSec=10
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
UNIT
    systemctl daemon-reload
    systemctl enable "$SERVICE" >/dev/null 2>&1
    systemctl restart "$SERVICE"
    echo "Servis başlatıldı: $SERVICE"

    # 6. Servis kodla kaydolunca machine.json oluşur (servis API'ye 30 saniyede bir sorar)
    if [ -n "$CODE" ]; then
        printf "Makine hesaba ekleniyor"
        for _ in $(seq 1 45); do
            if [ -f "$INSTALL_DIR/machine.json" ]; then
                echo
                echo "Kurulum tamamlandı. Makine hesaba eklendi; panelden iş ekleyebilirsin."
                echo "Servisin durumu: sudo systemctl status $SERVICE"
                exit 0
            fi
            printf "."
            sleep 1
        done
        echo
        echo "Servis çalışıyor ama makine henüz eklenmedi. Birkaç dakika içinde panelde görünmezse logu kontrol et:"
        echo "  sudo journalctl -u $SERVICE -n 50"
    else
        echo "Güncelleme tamamlandı."
    fi
}

main "$@"
