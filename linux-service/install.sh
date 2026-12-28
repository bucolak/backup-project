#!/bin/bash
# Linux kurulumu: yedekleme servisini kurar (ya da günceller) ve makineyi hesaba ekler.
# Paneldeki Ayarlar > Makineler > Makine ekle bölümünden kopyalanan komutla çalışır:
#   curl -fsSL https://<sunucu>/install.sh | sudo bash -s <kurulum kodu>
# Kod verilmeden çalıştırılırsa sadece güncelleme yapar (servis zaten kuruluysa): dosyalar yenilenir,
# makinenin kimliği (machine.json) ve ayarları korunur.
# Kaldırmak için kaldırma kodu gerekir (panel: Settings > Machines > Removal code):
#   curl -fsSL https://<sunucu>/install.sh | sudo bash -s -- --uninstall <kaldırma kodu>
#   Kod sunucuda doğrulanır (internet yoksa kaldırılamaz); sunucuya "kaldırıldım" der, makine panelden düşer;
#   servisi ve /opt/superbackup klasörünü siler.
# Bu dosyayı API sunar; __API_URL__ yerine API kendi adresini yazar.
# Otomatik güncelleme: servis bu betiği imzalı paketin içinden çıkarıp çalıştırır (systemd-run). Paket indirilmez
# (BYKUP_PACKAGE: servisin indirip kontrol ettiği paket), sunucunun adresi BYKUP_API_URL'den gelir.
set -euo pipefail

# Her şey main içinde: betik curl ile borudan (pipe) okunurken, alt komutlar betiğin geri kalanını
# yanlışlıkla okumasın diye bash önce bütün fonksiyonu okur, sonra çalıştırır.

fail() { echo "Error: $*" >&2; exit 1; }

# machine.json'dan bir alan (id / secret). Dosya şifreli: servisin kendisi okur (derlenmiş program ya da venv'deki
# Python). Eski sürümde (şifresiz dosya, --machine-field yok) dosyadan sed ile okunur.
machine_field() {
    local value=""
    if [ -x "$INSTALL_DIR/superbackup-service" ]; then
        value=$("$INSTALL_DIR/superbackup-service" --machine-field "$1" 2>/dev/null) || value=""
    elif [ -x "$INSTALL_DIR/venv/bin/python" ]; then
        value=$(cd "$INSTALL_DIR" && "$INSTALL_DIR/venv/bin/python" "$INSTALL_DIR/service.py" --machine-field "$1" 2>/dev/null) || value=""
    fi
    [ -n "$value" ] || value=$(sed -n 's/.*"'"$1"'"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$2" | head -n 1)
    echo "$value"
}

# Otomatik güncellemede eski sürüme dönüş. Program dosyaları (kimlik, ayarlar ve loglar hariç) önce $PREVIOUS'a
# kopyalanır. Yeni servis UPDATE_WAIT saniye içinde açılmazsa (açılınca started-<sürüm> yazar) ya da kurulum yarıda
# kalırsa eski dosyalar geri konur, eski sürüm başlar; servis açılınca "geri dönüldü" diye loglar, sunucuya bildirir.
# Kurulum sürerken elektrik giderse: açılışta servisten önce recover.sh çalışır (ExecStartPre), eski sürümü geri koyar.
UPDATE_DIR=/var/lib/superbackup-update
PREVIOUS="$UPDATE_DIR/previous"
UPDATE_WAIT=90

program_files() {
    find "$INSTALL_DIR" -mindepth 1 -maxdepth 1 ! -name '*.json' ! -name '*.json.old' ! -name 'logs' ! -name 'update.flag' "$@"
}

rollback() {
    [ "${UPDATE_OK:-1}" = 1 ] && return 0
    set +e
    echo "The new version did not start: restoring the previous version..."
    systemctl stop "$SERVICE" >/dev/null 2>&1
    program_files -exec rm -rf {} +
    cp -a "$PREVIOUS/." "$INSTALL_DIR/"
    echo "${BYKUP_VERSION:-?}" > "$UPDATE_DIR/rolled-back"
    rm -f "$UPDATE_DIR/installing"
    systemctl restart "$SERVICE" >/dev/null 2>&1
}

write_recover_script() {
    cat > "$UPDATE_DIR/recover.sh" <<'RECOVER'
#!/bin/sh
# Yarıda kalan otomatik güncelleme (kurulum sürerken bilgisayar kapandı): servis açılmadan önce eski sürüm geri konur.
# "installing" dosyasında kurulumun başladığı açılışın numarası var: aynı açılışsa kurulum şu an sürüyor, dokunulmaz.
D=/var/lib/superbackup-update
[ -f "$D/installing" ] && [ -d "$D/previous" ] || exit 0
[ "$(cat "$D/installing")" = "$(cat /proc/sys/kernel/random/boot_id)" ] && exit 0
find /opt/superbackup -mindepth 1 -maxdepth 1 ! -name '*.json' ! -name '*.json.old' ! -name logs ! -name update.flag -exec rm -rf {} +
cp -a "$D/previous/." /opt/superbackup/
cp "$D/version" "$D/rolled-back" 2>/dev/null || echo "?" > "$D/rolled-back"
rm -f "$D/installing"
exit 0
RECOVER
    chmod 700 "$UPDATE_DIR/recover.sh"
}

uninstall() {
    # Makine hesaba eklenmişse kaldırma kodu gerekir: önce kod sunucuda doğrulanır, sonra sunucuya haber verilir
    # (kod harcanır, makine hesaptan çıkar), en son servis ve klasör silinir. Kod yanlışsa hiçbir şey silinmez.
    REMOVAL_CODE=$(echo "${1:-}" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9-')
    if [ -f "$INSTALL_DIR/machine.json" ]; then
        ID=$(machine_field id "$INSTALL_DIR/machine.json")
        SECRET=$(machine_field secret "$INSTALL_DIR/machine.json")
        if [ -z "$REMOVAL_CODE" ]; then
            # Önce kodsuz sorulur: makine artık hiçbir hesapta değilse (panelden çıkmış) kod gerekmez
            STATUS=$(curl -sS -m 15 -o /dev/null -w "%{http_code}" -X POST "$API_URL/removal-codes/check" \
                     -H "Content-Type: application/json" -d "{\"machine_id\": \"$ID\", \"code\": \"\"}") \
                || fail "cannot reach the server ($API_URL). Uninstalling needs an internet connection to check the code."
            [ "$STATUS" = "200" ] || fail "a removal code is needed. Get it in the panel: Settings > Machines > Removal code. Then run: ... | sudo bash -s -- --uninstall <code>"
        fi
    fi
    if [ -f "$INSTALL_DIR/machine.json" ] && [ -n "$REMOVAL_CODE" ]; then
        printf "Checking removal code... "
        STATUS=$(curl -sS -m 15 -o /dev/null -w "%{http_code}" -X POST "$API_URL/removal-codes/check" \
                 -H "Content-Type: application/json" -d "{\"machine_id\": \"$ID\", \"code\": \"$REMOVAL_CODE\"}") \
            || { echo; fail "cannot reach the server ($API_URL). Uninstalling needs an internet connection to check the code."; }
        if [ "$STATUS" = "429" ]; then
            echo "too many wrong codes"; fail "try again in 10 minutes."
        elif [ "$STATUS" != "200" ]; then
            echo "invalid code"; fail "the removal code is wrong, expired or already used. Get a new one in the panel. Nothing was removed."
        fi
        echo "ok"
        # Gizli anahtar komut satırında değil (ps ile görünürdü): curl'e ayrı bir dosya tanıtıcısından verilir
        curl -fsS -m 10 -X POST "$API_URL/machine/removed" -H "X-Machine-Id: $ID" -H @<(printf 'X-Machine-Secret: %s\n' "$SECRET") \
            -H "Content-Type: application/json" -d "{\"code\": \"$REMOVAL_CODE\", \"via\": \"command\"}" >/dev/null \
            || fail "could not tell the server. Nothing was removed; try again."
    fi
    systemctl stop "$SERVICE" >/dev/null 2>&1 || true
    systemctl disable "$SERVICE" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$SERVICE.service"
    systemctl daemon-reload
    rm -rf "$INSTALL_DIR" /etc/superbackup "$UPDATE_DIR"   # program, kimlik, ayarlar, şifreleme anahtarı, güncelleme yedeği
    echo "Uninstalled: the service and $INSTALL_DIR were removed."
}

main() {
    API_URL="${BYKUP_API_URL:-__API_URL__}"
    INSTALL_DIR="/opt/superbackup"
    SERVICE="superbackup-service"
    CODE="${1:-}"

    [ "$(id -u)" -eq 0 ] || fail "run it as root (is sudo at the start of the command?)"
    command -v curl >/dev/null || fail "curl not found"

    if [ "$CODE" = "--uninstall" ]; then
        uninstall "${2:-}"
        exit 0
    fi

    # Eski adla kurulmuşsa (backup-service, /opt/backup-service): eski servis durdurulup kaldırılır, makinenin
    # kimliği ve ayarları yeni klasöre taşınır (güncellemede kod sorulmasın), eski klasör silinir
    if [ -f /etc/systemd/system/backup-service.service ] || [ -d /opt/backup-service ]; then
        echo "Moving the old version (backup-service) to the new name ($SERVICE)..."
        systemctl stop backup-service >/dev/null 2>&1 || true
        systemctl disable backup-service >/dev/null 2>&1 || true
        rm -f /etc/systemd/system/backup-service.service
        systemctl daemon-reload
        mkdir -p "$INSTALL_DIR"
        chmod 700 "$INSTALL_DIR"
        for f in machine.json config.json state.json history.json; do
            if [ -f "/opt/backup-service/$f" ] && [ ! -f "$INSTALL_DIR/$f" ]; then
                mv "/opt/backup-service/$f" "$INSTALL_DIR/$f"
            fi
        done
        rm -rf /opt/backup-service
    fi

    # Kod sadece harf, rakam ve tire olabilir (JSON'a güvenle yazılsın)
    CODE=$(echo "$CODE" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9-')

    if [ -z "$CODE" ]; then
        [ -f "$INSTALL_DIR/machine.json" ] || fail "a setup code is needed. Copy the command from the panel: Settings > Machines > Add a machine."
        echo "No code given: updating the installed service."
    else
        # 0. Servis zaten kurulu ve makine bir hesaptaysa yeni kodla tekrar eklenemez (Windows kurulumu da kod sormaz):
        #    yoksa aynı bilgisayar panelde iki kez görünür ve kaldırma kodu sorulmadan başka hesaba geçebilir.
        #    Makine artık hiçbir hesapta değilse (panelden çıkmış) eski kimlik bırakılır, kodla yeniden eklenir.
        if [ -f "$INSTALL_DIR/machine.json" ]; then
            ID=$(machine_field id "$INSTALL_DIR/machine.json")
            [ -n "$ID" ] || fail "could not read this machine's identity ($INSTALL_DIR/machine.json)."
            STATUS=$(curl -sS -m 15 -o /dev/null -w "%{http_code}" -X POST "$API_URL/removal-codes/check" \
                     -H "Content-Type: application/json" -d "{\"machine_id\": \"$ID\", \"code\": \"\"}") \
                || fail "cannot reach the server: $API_URL"
            if [ "$STATUS" = "400" ]; then
                fail "this machine is already added to an account. To add it to another account, first uninstall it with a removal code (panel: Settings > Machines > Removal code). To update it, run the command without a code."
            elif [ "$STATUS" != "200" ]; then
                fail "could not check this machine on the server (HTTP $STATUS). Try again."
            fi
        fi

        # 1. Önce kod kontrolü: yanlışsa hiçbir şey kurulmaz
        printf "Checking setup code... "
        ANSWER=$(curl -sS -X POST "$API_URL/machines/enroll/check" -H "Content-Type: application/json" \
                 -d "{\"code\": \"$CODE\"}" -w "\n%{http_code}") || fail "cannot reach the server: $API_URL"
        STATUS=$(echo "$ANSWER" | tail -n 1)
        if [ "$STATUS" = "429" ]; then
            echo "too many wrong codes"; fail "try again in 10 minutes."
        elif [ "$STATUS" != "200" ]; then
            echo "invalid code"; fail "the code is wrong, expired or already used. Create a new one in the panel. Nothing was installed."
        fi
        # Cevap {"company": "..."}: şirketin adı (Python gerekmesin diye sed ile)
        COMPANY=$(echo "$ANSWER" | head -n 1 | sed -n 's/.*"company"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
        echo "ok ($COMPANY)"
    fi

    # 2. Servis: sunucudan indirilir. Normalde derlenmiş program (build.sh üretir; Python gerekmez, makineye .py dosyası
    #    gitmez). Sunucuda henüz derlenmemişse .py dosyaları gelir: o zaman Python ortamı (venv) kurulur.
    if [ -n "${BYKUP_PACKAGE:-}" ] && [ -z "$CODE" ]; then
        # Otomatik güncelleme: paket servisin indirip imzasını kontrol ettiği dosya. Bir adım yarıda kalırsa servis
        # yine başlatılsın (eski ya da yeni dosyalarla), makine kapalı kalmasın.
        PACKAGE="$BYKUP_PACKAGE"
        [ -f "$PACKAGE" ] || fail "update package not found: $PACKAGE"
        AUTO_UPDATE=1
        mkdir -p "$UPDATE_DIR"
        chmod 700 "$UPDATE_DIR"
        # Önceki kurulum yarıda kalmışsa program klasörü bozuk olabilir: sağlam yedeğin üstüne yazılmaz, o kullanılır
        if [ ! -f "$UPDATE_DIR/installing" ] || [ ! -e "$PREVIOUS/superbackup-service" ]; then
            rm -rf "$PREVIOUS"
            mkdir -p "$PREVIOUS"
            program_files -exec cp -a {} "$PREVIOUS/" \;
        fi
        echo "${BYKUP_VERSION:-?}" > "$UPDATE_DIR/version"
        rm -f "$UPDATE_DIR/started-${BYKUP_VERSION:-}"
        cat /proc/sys/kernel/random/boot_id > "$UPDATE_DIR/installing"
        UPDATE_OK=0
        trap rollback EXIT   # buradan sonra bir adım yarıda kalırsa eski sürüm geri konur
    else
        echo "Downloading the service..."
        PACKAGE=$(mktemp)
        curl -fsSL "$API_URL/downloads/superbackup-linux.tar.gz" -o "$PACKAGE" \
            || { rm -f "$PACKAGE"; fail "could not download the service from $API_URL"; }
    fi
    # Önce listenin tamamı alınır: "tar | grep -q" olsaydı grep bulunca erken çıkar, tar yarıda kesilir ve pipefail
    # yüzünden sonuç "yok" sayılırdı (Python paketi derlenmiş sanılırdı)
    FILES=$(tar -tzf "$PACKAGE")
    if echo "$FILES" | grep -x '\(\./\)\?service\.py' >/dev/null; then
        PYTHON_PACKAGE=1
        command -v python3 >/dev/null || { rm -f "$PACKAGE"; fail "python3 not found (Debian/Ubuntu: sudo apt install python3)"; }
    else
        PYTHON_PACKAGE=0
    fi
    mkdir -p "$INSTALL_DIR"
    chmod 700 "$INSTALL_DIR"   # makinenin kimliği, ayarları ve program burada: sadece root girebilsin
    # Güncelleme notu: servis durdurulurken bunu görür, "servis elle durduruldu" diye haber vermez (açılınca siler)
    touch "$INSTALL_DIR/update.flag"
    systemctl stop "$SERVICE" >/dev/null 2>&1 || true
    # Önceki sürümün program dosyaları silinir; makineye özel dosyalar (.json: kimlik, ayarlar, durum, geçmiş) ve loglar
    # kalır. .py paketinde Python ortamı (venv) da kalır: paketler her güncellemede yeniden indirilmesin.
    if [ "$PYTHON_PACKAGE" = 1 ]; then KEEP_VENV=venv; else KEEP_VENV=.; fi
    find "$INSTALL_DIR" -mindepth 1 -maxdepth 1 ! -name '*.json' ! -name '*.json.old' ! -name 'logs' \
        ! -name 'update.flag' ! -name "$KEEP_VENV" -exec rm -rf {} +
    tar -xzf "$PACKAGE" -C "$INSTALL_DIR" --no-same-owner   # dosyalar root'un olsun (sunucudaki sahibi değil)
    rm -f "$PACKAGE"
    printf '{\n  "api_url": "%s"\n}\n' "$API_URL" > "$INSTALL_DIR/server.json"

    if [ "$PYTHON_PACKAGE" = 1 ]; then
        # Python sanal ortamı (venv) için gerekli paket: Debian/Ubuntu'da ayrı kurulur
        if ! python3 -m venv --help >/dev/null 2>&1 || ! python3 -c "import ensurepip" >/dev/null 2>&1; then
            if command -v apt-get >/dev/null; then
                echo "Installing python3-venv..."
                apt-get install -y -qq python3-venv </dev/null >/dev/null
            else
                fail "the python3 venv module is missing; install it with your distribution's package manager (python3-venv)"
            fi
        fi
        echo "Installing Python packages (the first install can take a while)..."
        [ -x "$INSTALL_DIR/venv/bin/python" ] || python3 -m venv "$INSTALL_DIR/venv"
        "$INSTALL_DIR/venv/bin/pip" install -q --upgrade pip >/dev/null
        "$INSTALL_DIR/venv/bin/pip" install -q -r "$INSTALL_DIR/requirements.txt"
        START="$INSTALL_DIR/venv/bin/python -u $INSTALL_DIR/service.py"
    else
        START="$INSTALL_DIR/superbackup-service"
    fi

    # 3. Kod verildiyse makine bu kodla yeni kimlik alacak: eski kimlik (varsa) kenara alınır
    if [ -n "$CODE" ]; then
        [ -f "$INSTALL_DIR/machine.json" ] && mv "$INSTALL_DIR/machine.json" "$INSTALL_DIR/machine.json.old"
        printf '{"code": "%s"}\n' "$CODE" > "$INSTALL_DIR/enroll.json"
        chmod 600 "$INSTALL_DIR/enroll.json"
    fi

    # 4. systemd servisi: root olarak çalışır (her klasörü okuyabilsin), çökerse 10 saniye sonra yeniden başlar
    cat > "/etc/systemd/system/$SERVICE.service" <<UNIT
[Unit]
Description=SuperBackup Service - backs up folders on this computer to the destinations (local disk, pCloud, Google Drive) set in the company's SuperBackup panel
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR
ExecStart=$START
Restart=on-failure
RestartSec=10
TimeoutStopSec=30
# Yarıda kalmış otomatik güncelleme varsa önce eski sürüm geri konur ("-": betik yoksa servis yine başlar)
ExecStartPre=-/bin/sh $UPDATE_DIR/recover.sh
# Servisin yazdığı dosyalar sadece root'un (UMask); /tmp'si kendine özel, başka kullanıcılar göremez (PrivateTmp)
UMask=0077
PrivateTmp=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
UNIT
    mkdir -p "$UPDATE_DIR"
    chmod 700 "$UPDATE_DIR"
    write_recover_script
    systemctl daemon-reload
    systemctl enable "$SERVICE" >/dev/null 2>&1
    systemctl restart "$SERVICE"
    echo "Service started: $SERVICE"

    if [ "${AUTO_UPDATE:-0}" = 1 ]; then
        # Yeni sürüm gerçekten açıldı mı: servis açılınca started-<sürüm> yazar
        for _ in $(seq 1 "$UPDATE_WAIT"); do
            if [ -f "$UPDATE_DIR/started-${BYKUP_VERSION:-}" ]; then
                UPDATE_OK=1
                rm -f "$UPDATE_DIR/installing"
                rm -rf "$PREVIOUS"
                echo "Update finished: version ${BYKUP_VERSION:-}"
                exit 0
            fi
            sleep 1
        done
        exit 1   # açılmadı: rollback (EXIT) eski sürümü geri koyar
    fi

    # 5. Servis kodla kaydolunca machine.json oluşur (servis API'ye 30 saniyede bir sorar)
    if [ -n "$CODE" ]; then
        printf "Adding the machine to the account"
        for _ in $(seq 1 45); do
            if [ -f "$INSTALL_DIR/machine.json" ]; then
                echo
                echo "Installed. The machine was added to the account; you can add jobs in the panel."
                echo "Service status: sudo systemctl status $SERVICE"
                exit 0
            fi
            printf "."
            sleep 1
        done
        echo
        echo "The service is running but the machine has not been added yet. If it does not appear in the panel"
        echo "within a few minutes, check the log:"
        echo "  sudo journalctl -u $SERVICE -n 50"
    else
        echo "Update finished."
    fi
}

main "$@"