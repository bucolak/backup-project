#!/bin/bash
# Linux kurulumu: SuperBackup servisini kurar (ya da günceller) ve makineyi hesaba ekler.
# Paneldeki Ayarlar > Makineler > Makine ekle bölümünden kopyalanan komutla çalışır:
#   curl -fsSL https://<sunucu>/install.sh | sudo bash -s <kurulum kodu>
# Kod verilmeden çalıştırılırsa sadece güncelleme yapar (servis kuruluysa ve makine hâlâ hesaptaysa): dosyalar
# yenilenir, makinenin kimliği (machine.json) ve ayarları korunur.
# Kaldırmak için: sudo superbackup-service remove <kaldırma kodu>  (kod panelde makinenin satırından alınır)
# Bu dosyayı API sunar; __API_URL__ yerine API kendi adresini yazar. Ekrana yazılanlar İngilizce.
set -euo pipefail

# Her şey main içinde: betik curl ile borudan (pipe) okunurken, alt komutlar betiğin geri kalanını
# yanlışlıkla okumasın diye bash önce bütün fonksiyonu okur, sonra çalıştırır.

fail() { echo "Error: $*" >&2; exit 1; }

main() {
    API_URL="__API_URL__"
    INSTALL_DIR="/opt/superbackup"
    SERVICE="superbackup-service"
    COMMAND="/usr/local/bin/superbackup-service"
    CODE="${1:-}"

    [ "$(id -u)" -eq 0 ] || fail "run it as root (is sudo at the start of the command?)"
    command -v curl >/dev/null || fail "curl not found"
    command -v python3 >/dev/null || fail "python3 not found (Debian/Ubuntu: sudo apt install python3)"

    # Kod sadece harf, rakam ve tire olabilir (JSON'a güvenle yazılsın)
    CODE=$(echo "$CODE" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9-')

    if [ -z "$CODE" ]; then
        [ -f "$INSTALL_DIR/machine.json" ] || fail "a setup code is needed. Copy the command from the panel: Settings > Machines > Add a machine."
        # Kodsuz çalıştırma sadece güncelleme: makinenin kimliği sunucuda hâlâ bir hesapta çalışan makine olmalı
        CHECK=$(curl -sS -X POST "$API_URL/machines/check" -H "Content-Type: application/json" \
                --data-binary @"$INSTALL_DIR/machine.json") || fail "cannot reach the server: $API_URL"
        case "$CHECK" in
            *'"in_account":true'*) ;;
            *) fail "this machine is not linked to an account anymore (it was removed, or the server was reset). Create a setup code in the panel and run the command with it." ;;
        esac
        echo "No code given: updating the installed service."
    else
        # 1. Önce kod kontrolü: yanlışsa hiçbir şey kurulmaz
        printf "Checking setup code... "
        ANSWER=$(curl -sS -X POST "$API_URL/machines/enroll/check" -H "Content-Type: application/json" \
                 -d "{\"code\": \"$CODE\"}" -w "\n%{http_code}") || fail "cannot reach the server: $API_URL"
        STATUS=$(echo "$ANSWER" | tail -n 1)
        if [ "$STATUS" = "429" ]; then
            echo "too many wrong codes"; fail "try again in 10 minutes."
        elif [ "$STATUS" != "200" ]; then
            case "$ANSWER" in
                *removal_code*) echo "this is a removal code"; fail "create a setup code in the panel: Settings > Machines > Add a machine. Nothing was installed." ;;
                *) echo "invalid code"; fail "the code is wrong, expired or already used. Create a new one in the panel. Nothing was installed." ;;
            esac
        fi
        COMPANY=$(echo "$ANSWER" | head -n 1 | python3 -c 'import json, sys; print(json.load(sys.stdin)["company"])')
        echo "ok ($COMPANY)"
    fi

    # 2. Eski adla kurulmuş servis (backup-service, /opt/backup-service) varsa kaldırılır: iki servis aynı anda çalışmasın
    if [ -f /etc/systemd/system/backup-service.service ] || [ -d /opt/backup-service ]; then
        echo "Removing the old version (backup-service)..."
        systemctl stop backup-service >/dev/null 2>&1 || true
        systemctl disable backup-service >/dev/null 2>&1 || true
        rm -f /etc/systemd/system/backup-service.service
        systemctl daemon-reload
        rm -rf /opt/backup-service
    fi

    # 3. Python sanal ortamı (venv) için gerekli paket: Debian/Ubuntu'da ayrı kurulur
    if ! python3 -m venv --help >/dev/null 2>&1 || ! python3 -c "import ensurepip" >/dev/null 2>&1; then
        if command -v apt-get >/dev/null; then
            echo "Installing python3-venv..."
            apt-get install -y -qq python3-venv </dev/null >/dev/null
        else
            fail "the python3 venv module is missing; install it with your distribution's package manager (python3-venv)"
        fi
    fi

    # 4. Servis dosyaları: sunucudan indirilip kurulum klasörüne açılır (makineye özel dosyalara dokunulmaz)
    echo "Downloading the service to $INSTALL_DIR ..."
    mkdir -p "$INSTALL_DIR"
    chmod 700 "$INSTALL_DIR"   # makinenin gizli anahtarı (machine.json) burada: sadece root okuyabilsin
    curl -fsSL "$API_URL/downloads/linux-service.tar.gz" | tar -xz -C "$INSTALL_DIR"
    printf '{\n  "api_url": "%s"\n}\n' "$API_URL" > "$INSTALL_DIR/server.json"

    echo "Installing Python packages (the first install can take a while)..."
    [ -x "$INSTALL_DIR/venv/bin/python" ] || python3 -m venv "$INSTALL_DIR/venv"
    "$INSTALL_DIR/venv/bin/pip" install -q --upgrade pip >/dev/null
    "$INSTALL_DIR/venv/bin/pip" install -q -r "$INSTALL_DIR/requirements.txt"

    # 5. Kod verildiyse makine bu kodla yeni kimlik alacak: eski kimlik (varsa) silinir
    if [ -n "$CODE" ]; then
        rm -f "$INSTALL_DIR/machine.json" "$INSTALL_DIR/machine.json.old"
        printf '{"code": "%s"}\n' "$CODE" > "$INSTALL_DIR/enroll.json"
        chmod 600 "$INSTALL_DIR/enroll.json"
    fi

    # 6. Kaldırma komutu: sudo superbackup-service remove <kaldırma kodu>
    printf '#!/bin/sh\n# SuperBackup: sudo superbackup-service remove <removal code>\nexec %s/venv/bin/python %s/service.py command "$@"\n' \
        "$INSTALL_DIR" "$INSTALL_DIR" > "$COMMAND"
    chmod 755 "$COMMAND"

    # 7. systemd servisi: root olarak çalışır (her klasörü okuyabilsin), çökerse 10 saniye sonra yeniden başlar
    echo "Installing systemd service: $SERVICE"
    cat > "/etc/systemd/system/$SERVICE.service" <<UNIT
[Unit]
Description=SuperBackup Service - backs up folders on this computer to the destinations set in the company's SuperBackup panel. Remove it with: sudo superbackup-service remove CODE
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
    echo "Starting service... running"

    # 8. Servis kodla kaydolunca machine.json oluşur (servis açılınca hemen kaydolur)
    if [ -n "$CODE" ]; then
        printf "Adding the machine to the account"
        for _ in $(seq 1 45); do
            if [ -f "$INSTALL_DIR/machine.json" ]; then
                echo
                echo "Installed. This machine was added to the account; you can add jobs in the panel."
                echo "Service status: sudo systemctl status $SERVICE"
                echo "To remove it:   sudo superbackup-service remove <removal code from the panel>"
                exit 0
            fi
            printf "."
            sleep 1
        done
        echo
        echo "The service is running but the machine has not been added yet. If it does not appear in the panel"
        echo "within a few minutes, check the log: sudo journalctl -u $SERVICE -n 50"
    else
        echo "Update finished."
    fi
}

main "$@"