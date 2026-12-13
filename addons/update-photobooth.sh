#!/usr/bin/env bash
# ---------------------------------------------------------------------------------------------
# Photobooth-Version wechseln, ohne die laufende Box anzufassen, bis alles geprüft ist.
#
#   sudo bash update-photobooth.sh upgrade [BRANCH]  alles in einem: prepare → test → forget-previous → switch
#                                                     (bricht ab, sobald ein Schritt scheitert; Box bleibt dann unverändert)
#   sudo bash update-photobooth.sh prepare [BRANCH]  neue Version neben der laufenden bauen (/var/www/photobooth-next)
#                                                     BRANCH aus github.com/seppelp/photobooth, Standard: fotobox
#   sudo bash update-photobooth.sh test               Probelauf der neuen Version (nur lokal, Port 8097)
#   sudo bash update-photobooth.sh switch             umschalten (~1 min Pause); alte Version bleibt als photobooth-vorher
#   sudo bash update-photobooth.sh rollback           zurück zur vorherigen Version (~1 min)
#   sudo bash update-photobooth.sh forget-previous    vorherige Version löschen (wenn die neue sich bewährt hat)
#
# Fotos (data/), private/, die eigene Konfiguration und lokale Dateien (Logo, welcome/.skip_welcome) werden beim
# Umschalten verschoben bzw. übernommen – nie kopiert und nie gelöscht. Der Photobooth-Installer wird NICHT benutzt
# (er installiert u. a. eine andere PHP-Version).
# ---------------------------------------------------------------------------------------------
set -euo pipefail
say()  { printf '\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33m!!  %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[31mFEHLER: %s\033[0m\n' "$*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "Bitte mit sudo ausführen"

LIVE=/var/www/html
NEXT=/var/www/photobooth-next
PREV=/var/www/photobooth-vorher
REPO=https://github.com/seppelp/photobooth.git
WEB=$(stat -c %U "$LIVE")
SERVICES=(photobooth-agent photobooth-watch photobooth-upload photobooth-printer-watch)
as_web() { runuser -u "$WEB" -- env HOME=/var/www "$@"; }
# Photobooth startet beim Seitenaufruf Node-Hintergrunddienste (sync-to-drive, remotebuzzer) aus seinem Verzeichnis.
# Die müssen mit ihrer Version enden – sonst laufen sie aus dem alten Ordner weiter oder halten Ports fest.
kill_helpers() { pkill -u "$WEB" -f "^/usr/bin/node $1/" 2>/dev/null || true; }

# Lokale, nicht versionierte Dateien, die mit umziehen müssen (alles außer data/ und private/, die verschoben werden)
carry_over() {  # $1 = von, $2 = nach
    local src=$1 dst=$2 f
    while IFS= read -r f; do
        case "$f" in data/*|private/*|api/*.jpg|HEAD) continue ;; esac
        install -d -o "$WEB" -g "$WEB" "$dst/$(dirname "$f")"
        cp -a "$src/$f" "$dst/$f"
        echo "   übernommen: $f"
    done < <(cd "$src" && git -c safe.directory="$src" ls-files --others --exclude-standard; \
             cd "$src" && for f in config/* welcome/.skip_welcome; do [[ -f $f ]] && ! git -c safe.directory="$src" ls-files --error-unmatch "$f" >/dev/null 2>&1 && echo "$f"; done)
}

stop_all()  { systemctl stop "${SERVICES[@]}" apache2; kill_helpers "$LIVE"; }
start_all() { systemctl start apache2; bash "$LIVE/addons/install.sh" --kiosk "${SUDO_USER:-}" >/tmp/photobooth-install.log 2>&1 \
                || { warn "install.sh meldet Fehler – siehe /tmp/photobooth-install.log"; return 1; }; tail -n 12 /tmp/photobooth-install.log; }

check_idle() {
    local newest
    newest=$(find "$LIVE/data/images" "$LIVE/data/print" -type f -newermt '-2 minutes' 2>/dev/null | head -n 1)
    if [[ -n $newest ]] || pgrep -x gphoto2 >/dev/null || [[ -n $(lpstat -o 2>/dev/null) ]]; then
        [[ ${FORCE:-0} == 1 ]] || die "Die Box ist gerade in Benutzung (Foto/Druck in den letzten 2 Minuten). Später erneut, oder FORCE=1."
    fi
}

case "${1:-}" in
prepare)
    REF=${2:-fotobox}
    [[ $REF =~ ^[A-Za-z0-9._/-]+$ ]] || die "Ungültiger Branch"
    want=$(git ls-remote "$REPO" "refs/heads/$REF" | cut -f1)
    [[ -n $want ]] || die "Branch $REF nicht gefunden"
    if [[ -f $NEXT/resources/js/core.js && -f $NEXT/vendor/autoload.php ]] \
       && [[ $(git -C "$NEXT" -c safe.directory="$NEXT" rev-parse HEAD 2>/dev/null) == "$want" ]]; then
        say "Stand ${want:0:8} ist in $NEXT schon gebaut – überspringe den Bau"
        exit 0
    fi
    say "Neue Version '$REF' (${want:0:8}) in $NEXT bauen (die laufende Box bleibt unberührt)"
    rm -rf "$NEXT"
    install -d -o "$WEB" -g "$WEB" "$NEXT"
    as_web git -c safe.directory='*' clone -q --no-checkout "$LIVE" "$NEXT"
    as_web git -C "$NEXT" fetch -q "$REPO" "$REF"
    as_web git -C "$NEXT" checkout -q -B fotobox FETCH_HEAD
    as_web git -C "$NEXT" remote set-url origin "$REPO"
    echo "   Stand: $(as_web git -C "$NEXT" log -1 --format='%h %cs %s')"
    cp -a "$LIVE/config/my.config.inc.php" "$NEXT/config/" 2>/dev/null || true
    say "PHP-Abhängigkeiten (composer)"
    (cd "$NEXT" && as_web php bin/composer install --no-dev --no-interaction --no-progress --optimize-autoloader 2>&1 | tail -n 3)
    say "JavaScript-Abhängigkeiten (npm ci) – lädt aus dem Netz, kann dauern"
    (cd "$NEXT" && as_web npm ci --no-audit --no-fund --loglevel=error 2>&1 | tail -n 3)
    say "Oberfläche bauen (gulp)"
    (cd "$NEXT" && as_web npx gulp 2>&1 | tail -n 3)
    (cd "$NEXT" && as_web sh -c 'git log --format="%h %s" -n 20 > HEAD')
    [[ -f $NEXT/resources/js/core.js && -f $NEXT/vendor/autoload.php ]] || die "Build unvollständig"
    say "Fertig. Weiter mit: sudo bash $0 test"
    ;;
test)
    [[ -f $NEXT/vendor/autoload.php ]] || die "Erst prepare ausführen"
    say "Probelauf der neuen Version auf 127.0.0.1:8097 (Fotos der laufenden Feier werden nicht benutzt)"
    pkill -f "^php -S 127.0.0.1:8097" 2>/dev/null || true
    kill_helpers "$NEXT"
    ss -ltn | grep -q ':8097\b' && die "Port 8097 ist belegt: $(ss -ltnp | grep ':8097\b')"
    (cd "$NEXT" && setsid runuser -u "$WEB" -- php -S 127.0.0.1:8097 -t "$NEXT" >/tmp/photobooth-next-test.log 2>&1 &)
    sleep 2
    fail=0
    for p in / /admin/ /gallery/ /api/printerStatus.php /api/settings.php; do
        code=$(curl -s --max-time 60 -o /tmp/pbn.out -w '%{http_code}' "http://127.0.0.1:8097$p" || true)
        if [[ $code =~ ^(200|302)$ ]] && ! grep -qiE 'fatal error|uncaught|parse error' /tmp/pbn.out; then echo "   ok  $code $p"; else echo "   FEHLER $code $p"; fail=1; fi
    done
    n=$(as_web php "$NEXT/addons/remote/agent/php/export.php" "$NEXT" 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["photobooth_version"], sum(len(s["settings"]) for s in d["sections"]))' 2>/dev/null) \
        && echo "   ok  Fernsteuerung liest $n Einstellungen" || { echo "   FEHLER Fernsteuerungs-Export"; fail=1; }
    as_web php "$NEXT/addons/lib/photobooth-config.php" "$NEXT" --get ftp.async >/dev/null && echo "   ok  Zusatzdienste lesen die Konfiguration" || fail=1
    pkill -f "^php -S 127.0.0.1:8097" 2>/dev/null || true
    sleep 1; kill_helpers "$NEXT"
    rm -f /tmp/pbn.out
    [[ $fail == 0 ]] && say "Probelauf bestanden. Umschalten mit: sudo bash $0 switch" || die "Probelauf fehlgeschlagen – nichts umgeschaltet (Log: /tmp/photobooth-next-test.log)"
    ;;
switch)
    [[ -f $NEXT/vendor/autoload.php && -f $NEXT/resources/js/core.js ]] || die "Erst prepare und test ausführen"
    [[ ! -e $PREV ]] || die "$PREV existiert noch (letztes Update). Erst prüfen und entfernen: sudo rm -rf $PREV"
    check_idle
    say "Umschalten – Photobooth ist jetzt kurz nicht erreichbar"
    echo "   vorher: $(git -C "$LIVE" -c safe.directory="$LIVE" log -1 --format='%h %s')"
    stop_all
    mv "$LIVE" "$PREV"
    mv "$NEXT" "$LIVE"
    for d in data private; do
        rm -rf "${LIVE:?}/$d"
        [[ -d $PREV/$d ]] && mv "$PREV/$d" "$LIVE/$d"
    done
    carry_over "$PREV" "$LIVE"
    chown -R "$WEB:$WEB" "$LIVE/config"
    start_all || warn "Bitte prüfen; zurück mit: sudo bash $LIVE/addons/update-photobooth.sh rollback"
    code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/)
    echo "   Startseite: HTTP $code · jetzt: $(git -C "$LIVE" -c safe.directory="$LIVE" log -1 --format='%h %s')"
    say "Umgeschaltet. Alte Version liegt in $PREV (Zurück: sudo bash $LIVE/addons/update-photobooth.sh rollback)"
    ;;
rollback)
    [[ -d $PREV ]] || die "Keine vorherige Version in $PREV"
    FORCE=${FORCE:-0} check_idle
    say "Zurück zur vorherigen Version"
    stop_all
    rm -rf "$NEXT"
    mv "$LIVE" "$NEXT"
    mv "$PREV" "$LIVE"
    for d in data private; do
        rm -rf "${LIVE:?}/$d"
        [[ -d $NEXT/$d ]] && mv "$NEXT/$d" "$LIVE/$d"
    done
    # Einstellungen, die zwischenzeitlich geändert wurden, mitnehmen (ältere Versionen ignorieren unbekannte Schlüssel)
    cp -a "$NEXT/config/my.config.inc.php" "$LIVE/config/my.config.inc.php"
    start_all || true
    echo "   Startseite: HTTP $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/) · jetzt: $(git -C "$LIVE" -c safe.directory="$LIVE" log -1 --format='%h %s')"
    say "Zurückgestellt. Die verworfene Version liegt in $NEXT"
    ;;
upgrade)
    REF=${2:-fotobox}
    bash "$0" prepare "$REF" || die "Bau fehlgeschlagen – nichts geändert"
    bash "$0" test || die "Probelauf fehlgeschlagen – nichts geändert"
    check_idle
    bash "$0" forget-previous
    bash "$0" switch
    ;;
forget-previous)
    [[ -d $PREV ]] || { echo "Keine vorherige Version vorhanden."; exit 0; }
    [[ -d $PREV/data/images ]] && die "$PREV enthält Fotos (data/images) – nicht automatisch löschen, bitte prüfen"
    echo "   vorherige Version: $(git -C "$PREV" -c safe.directory="$PREV" log -1 --format='%h %cs %s' 2>/dev/null)"
    kill_helpers "$PREV"
    rm -rf "$PREV"
    say "Vorherige Version entfernt. Ein Zurück ist erst nach dem nächsten switch wieder möglich."
    ;;
*)
    sed -n '2,18p' "$0"; exit 1 ;;
esac
