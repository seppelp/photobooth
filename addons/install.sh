#!/usr/bin/env bash
# ---------------------------------------------------------------------------------------------
# Fotobox-Erweiterungen für Photobooth installieren bzw. aktualisieren (beliebig oft ausführbar).
#
#   sudo bash addons/install.sh [Optionen]
#
#   --remote-url URL     Fernsteuerung einschalten und Server setzen (https://…)
#   --remote-ip IP       feste IP des Servers (wenn das Netz der Box den Namen nicht kennt)
#   --token-file DATEI   Box-Token vom Server übernehmen (Datei wird danach gelöscht)
#   --gallery-url URL    Galerie-Adresse (Photobooth → FTP → Webseite), muss https sein
#   --enable-ftp         FTP-Upload einschalten (Hintergrund-Upload ist Standard)
#   --kiosk [BENUTZER]   Kiosk-Betrieb: keine Absturz-/Update-Fenster (apport, whoopsie, update-notifier)
#                        und Kamera nicht vom Desktop einbinden lassen (gvfs-gphoto2). BENUTZER = der am
#                        Bildschirm angemeldete Benutzer, Standard: wer sudo aufruft
#
# Installiert: Hintergrund-Upload (photobooth-upload + photobooth-watch), Druckerwächter
# (photobooth-printer-watch), Fernsteuerungs-Agent (photobooth-agent, nur mit Token),
# Kamera-Wrapper /usr/local/bin/capture. Alle Dienste laufen als www-data und lesen ihre
# Einstellungen live aus Photobooth – ein Import-Schritt nach Änderungen ist nicht nötig.
# ---------------------------------------------------------------------------------------------
set -euo pipefail

say()  { printf '\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33m!!  %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[31mFEHLER: %s\033[0m\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "Bitte mit sudo ausführen: sudo bash $0"
SRC=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(realpath -- "$SRC/..")
REMOTE_URL="" REMOTE_IP="" TOKEN_FILE="" GALLERY_URL="" ENABLE_FTP=0 KIOSK=0 KIOSK_USER=${SUDO_USER:-}
while [[ $# -gt 0 ]]; do
    case "$1" in
        --remote-url) REMOTE_URL=${2:?}; shift 2 ;;
        --remote-ip) REMOTE_IP=${2:?}; shift 2 ;;
        --token-file) TOKEN_FILE=${2:?}; shift 2 ;;
        --gallery-url) GALLERY_URL=${2:?}; shift 2 ;;
        --enable-ftp) ENABLE_FTP=1; shift ;;
        --kiosk) KIOSK=1; shift; if [[ $# -gt 0 && $1 != --* ]]; then KIOSK_USER=$1; shift; fi ;;
        -h|--help) sed -n '2,23p' "$0"; exit 0 ;;
        *) die "Unbekannte Option: $1" ;;
    esac
done
[[ -z $REMOTE_URL || $REMOTE_URL =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?/?$ ]] || die "--remote-url muss https://host sein"
[[ -z $GALLERY_URL || $GALLERY_URL =~ ^https:// ]] || die "--gallery-url muss mit https:// beginnen"
[[ -z $REMOTE_IP ]] || python3 -c 'import ipaddress,sys; ipaddress.ip_address(sys.argv[1])' "$REMOTE_IP" 2>/dev/null || die "--remote-ip ist keine IP-Adresse"

WEB_USER=$(stat -c %U "$ROOT/config")
WEB_GROUP=$(stat -c %G "$ROOT/config")
command -v php >/dev/null || die "php fehlt"
command -v systemctl >/dev/null || die "systemd fehlt"
python3 -c 'import sys; assert sys.version_info >= (3, 9)' || die "Python 3.9 oder neuer nötig"
[[ -f $ROOT/vendor/autoload.php ]] || die "$ROOT ist keine Photobooth-Installation"
grep -q "addRemoteControl" "$ROOT/src/Configuration/PhotoboothConfiguration.php" \
    || die "Diese Photobooth enthält die Fotobox-Erweiterungen nicht (Branch fotobox aus github.com/seppelp/photobooth auschecken)"
as_web() { runuser -u "$WEB_USER" -- "$@"; }

# 1) addons/ liegt im Web-Verzeichnis: per HTTP sperren (zusätzlich zum CLI-Schutz in jeder PHP-Datei)
if command -v a2enconf >/dev/null; then
    say "Apache: $ROOT/addons sperren"
    cat > /etc/apache2/conf-available/photobooth-addons.conf <<EOF
# Fotobox-Erweiterungen: nur lokal (CLI/systemd), nie per HTTP
<Directory "$ROOT/addons">
    Require all denied
</Directory>
EOF
    a2enconf -q photobooth-addons
    apache2ctl -t >/dev/null 2>&1 && systemctl reload apache2 || warn "Apache-Konfiguration fehlerhaft – bitte prüfen (apache2ctl -t)"
else
    warn "Kein Apache gefunden: $ROOT/addons bitte im Webserver selbst sperren"
fi

# 2) Programme
say "Programme nach /opt kopieren"
install -d -m 0755 /opt/photobooth-addons/lib /opt/photobooth-addons/printer-watch /opt/photobooth-addons/remote/agent/php /opt/photobooth-upload
install -m 0644 "$SRC/lib/photobooth-config.php" /opt/photobooth-addons/lib/
install -m 0755 "$SRC/printer-watch/printer-watch.sh" /opt/photobooth-addons/printer-watch/
install -m 0644 "$SRC/remote/agent/photobooth_agent.py" /opt/photobooth-addons/remote/agent/
install -m 0644 "$SRC"/remote/agent/php/*.php /opt/photobooth-addons/remote/agent/php/
install -m 0755 "$SRC/async-upload/upload.py" "$SRC/async-upload/watch.py" /opt/photobooth-upload/
install -m 0644 "$SRC/async-upload/import-photobooth.php" "$SRC/async-upload/config.example.json" /opt/photobooth-upload/
printf '#!/bin/sh\nexec /usr/bin/python3 /opt/photobooth-upload/upload.py "$@"\n' > /usr/local/bin/photobooth-upload
chmod 0755 /usr/local/bin/photobooth-upload
install -m 0755 "$SRC/camera/capture" /usr/local/bin/capture

# 3) Uploader: Einstellungen künftig live aus Photobooth (Zugang/Ziel nicht mehr in config.json)
say "Uploader-Konfiguration"
install -d -m 0750 -o root -g "$WEB_GROUP" /etc/photobooth-upload
install -d -m 0700 -o "$WEB_USER" -g "$WEB_GROUP" /var/lib/photobooth-upload
python3 - "$ROOT" "$WEB_USER" "$SRC/async-upload/config.example.json" <<'PY'
import datetime, json, os, shutil, sys
from pathlib import Path
root, web_user, example = sys.argv[1:4]
path = Path("/etc/photobooth-upload/config.json")
new = json.loads(Path(example).read_text())
if path.exists():
    old = json.loads(path.read_text())
    if old.get("source") == "photobooth":
        print("   bereits auf Photobooth-Einstellungen umgestellt")
        sys.exit(0)
    backup = path.with_name("config.json.vor-umstellung-" + datetime.date.today().isoformat())
    shutil.copy2(path, backup)
    print("   alte Konfiguration gesichert:", backup)
    for key in ("state_dir", "network_timeout", "poll_seconds", "reserve_free_mb"):
        if key in old:
            new[key] = old[key]
    for key in ("passive", "known_hosts", "key_file"):
        if key in old.get("remote", {}):
            new["remote"][key] = old["remote"][key]
    new["gallery"] = {"enabled": old.get("gallery", {}).get("enabled", True)}
new.update(photobooth_root=root, web_user=web_user, images_dir=root + "/data/images", thumbs_dir=root + "/data/thumbs")
tmp = path.with_suffix(".tmp")
tmp.write_text(json.dumps(new, ensure_ascii=False, indent=2) + "\n")
os.chmod(tmp, 0o640)
shutil.chown(tmp, "root", Path("/etc/photobooth-upload").group())
os.replace(tmp, path)
print("   Zugang, Ziel und Galerie kommen jetzt aus Photobooth (Adminpanel → FTP)")
PY

# 4) Fernsteuerung: Token (nur root und www-data lesbar), Archiv
install -d -m 0750 -o root -g "$WEB_GROUP" /etc/photobooth-agent
if [[ -n $TOKEN_FILE ]]; then
    install -m 0640 -o root -g "$WEB_GROUP" "$TOKEN_FILE" /etc/photobooth-agent/token
    rm -f -- "$TOKEN_FILE"
    say "Box-Token übernommen"
elif [[ -n $REMOTE_URL && ! -s /etc/photobooth-agent/token ]]; then
    read -rsp 'Box-Token (Eingabe unsichtbar): ' token; echo
    (umask 027; printf '%s\n' "$token" > /etc/photobooth-agent/token)
    chown root:"$WEB_GROUP" /etc/photobooth-agent/token
fi
[[ -f /etc/photobooth-agent/token ]] && chmod 0640 /etc/photobooth-agent/token && chown root:"$WEB_GROUP" /etc/photobooth-agent/token
install -d -m 2750 -o "$WEB_USER" -g "$WEB_GROUP" /srv/fotobox-archiv
install -d -m 0700 -o "$WEB_USER" -g "$WEB_GROUP" /var/lib/photobooth-agent

# 5) Photobooth-Einstellungen (nur was per Option verlangt wurde; vorher Sicherung)
changes=$(python3 - "$REMOTE_URL" "$REMOTE_IP" "$GALLERY_URL" "$ENABLE_FTP" <<'PY'
import json, sys
url, ip, gallery, ftp = sys.argv[1:5]
c = {}
if url:
    c.update({"remotecontrol[enabled]": True, "remotecontrol[server_url]": url.rstrip("/"), "remotecontrol[server_ip]": ip})
if gallery:
    c["ftp[website]"] = gallery.rstrip("/")
if ftp == "1":
    c.update({"ftp[enabled]": True, "ftp[async]": True})
print(json.dumps({"changes": c}) if c else "")
PY
)
if [[ -n $changes ]]; then
    say "Photobooth-Einstellungen setzen"
    install -d -m 0700 -o "$WEB_USER" -g "$WEB_GROUP" /var/lib/photobooth-agent/config-backups
    as_web cp "$ROOT/config/my.config.inc.php" "/var/lib/photobooth-agent/config-backups/my.config.inc.php.$(date +%Y%m%d-%H%M%S)-install"
    printf '%s' "$changes" | as_web php /opt/photobooth-addons/remote/agent/php/apply.php "$ROOT" --local
    echo
fi

# 5b) Kiosk: keine Systemfenster vor den Gästen
if [[ $KIOSK -eq 1 ]]; then
    say "Kiosk: Absturz- und Update-Fenster abschalten"
    [[ -f /etc/default/apport ]] && sed -i 's/^enabled=1/enabled=0/' /etc/default/apport
    systemctl disable --now apport.service >/dev/null 2>&1 || true
    systemctl disable --now whoopsie.path whoopsie.service >/dev/null 2>&1 || true
    systemctl mask whoopsie.path >/dev/null 2>&1 || true
    rm -f /var/crash/*.crash /var/crash/*.upload /var/crash/*.uploaded
    if [[ -n $KIOSK_USER ]] && id "$KIOSK_USER" >/dev/null 2>&1; then
        home=$(getent passwd "$KIOSK_USER" | cut -d: -f6)
        runuser -u "$KIOSK_USER" -- mkdir -p "$home/.config/autostart"
        printf '[Desktop Entry]\nType=Application\nName=Update Notifier\nExec=update-notifier\nHidden=true\nX-GNOME-Autostart-enabled=false\n' \
            | runuser -u "$KIOSK_USER" -- tee "$home/.config/autostart/update-notifier.desktop" >/dev/null
        # Absturz-Hinweis und Kamera-Einbindung durch den Desktop („Could not claim the USB device“)
        systemctl --user -M "$KIOSK_USER@" mask --now update-notifier-crash.path update-notifier-crash.service \
            gvfs-gphoto2-volume-monitor.service >/dev/null 2>&1 \
            || warn "Benutzerdienste von $KIOSK_USER nicht erreichbar (nicht angemeldet?) – später erneut mit --kiosk"
        pkill -u "$KIOSK_USER" -x update-notifier 2>/dev/null || true
        echo "   für Benutzer $KIOSK_USER: update-notifier aus, Absturz-Hinweis und gvfs-gphoto2 gesperrt"
    else
        warn "--kiosk: kein Bildschirm-Benutzer bekannt (sudo bash install.sh --kiosk BENUTZER)"
    fi
fi

# 6) Dienste
say "Dienste einrichten"
for unit in "$SRC/async-upload/photobooth-upload.service" "$SRC/async-upload/photobooth-watch.service" \
            "$SRC/printer-watch/photobooth-printer-watch.service" "$SRC/remote/agent/photobooth-agent.service"; do
    sed -e "s/^User=www-data$/User=$WEB_USER/" -e "s/^Group=www-data$/Group=$WEB_GROUP/" \
        -e "s#/var/www/html#$ROOT#g" "$unit" > "/etc/systemd/system/$(basename "$unit")"
done
systemctl daemon-reload
# früherer Druckerwächter als Benutzerdienst (selphy-wach) wird durch photobooth-printer-watch ersetzt
for f in /home/*/.config/systemd/user/selphy-wach.service; do
    [[ -e $f ]] || continue
    u=$(stat -c %U "$f")
    systemctl --user -M "$u@" disable --now selphy-wach.service >/dev/null 2>&1 \
        && say "alten Benutzerdienst selphy-wach von $u abgeschaltet" \
        || warn "selphy-wach von $u bitte selbst abschalten: systemctl --user disable --now selphy-wach"
done
systemctl enable --quiet photobooth-upload.service photobooth-watch.service photobooth-printer-watch.service
systemctl restart photobooth-upload.service photobooth-watch.service photobooth-printer-watch.service
if [[ -s /etc/photobooth-agent/token ]]; then
    systemctl enable --quiet photobooth-agent.service
    systemctl restart photobooth-agent.service
else
    systemctl disable --now --quiet photobooth-agent.service 2>/dev/null || true
    warn "Kein Box-Token: Fernsteuerungs-Agent nicht gestartet (später mit --token-file DATEI)"
fi

# 7) Zusammenfassung
sleep 3
say "Status"
for s in photobooth-upload photobooth-watch photobooth-printer-watch photobooth-agent; do
    printf '   %-26s %s\n' "$s" "$(systemctl is-active "$s.service" 2>/dev/null || true)"
done
as_web /usr/local/bin/photobooth-upload status | sed 's/^/   /' || true
echo "   Logs: journalctl -u photobooth-upload -u photobooth-watch -u photobooth-printer-watch -u photobooth-agent -f"
