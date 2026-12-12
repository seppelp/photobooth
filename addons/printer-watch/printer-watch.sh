#!/usr/bin/env bash
# ---------------------------------------------------------------------
# printer-watch.sh -- haelt die Druckerwarteschlange der Fotobox am Laufen
# (frueher selphy-wach). Gesteuert ueber Photobooth: Adminpanel -> Drucken ->
# "Angehaltene Druckerwarteschlange automatisch fortsetzen" (print.auto_resume,
# Standard: an). Der Drucker kommt aus dem Photobooth-Druckbefehl (-d/-P),
# sonst ist es der CUPS-Standarddrucker.
#
# Der SELPHY pausiert die CUPS-Warteschlange, wenn das Papier leer ist
# oder er sich im Standby vom USB abgemeldet hat. Sie bleibt pausiert,
# bis jemand den Drucker von Hand wieder aktiviert -- auf einer Feier
# merkt das niemand.
#
# Dieses Skript arbeitet NICHT zeitgesteuert, sondern reagiert nur auf
# einen neuen Druckauftrag: Wer ausloest, will ein Bild. Erst dann wird
# die Warteschlange bereinigt und wieder aktiviert. Solange niemand
# ausloest, bleibt der Drucker in Ruhe -- er soll nicht alle paar
# Sekunden ins Leere fahren, waehrend die Kassette zum Nachlegen
# herausgezogen ist.
#
# Abgefragt wird ausschliesslich CUPS (lokaler Socket), nie der Drucker
# selbst. Laeuft als www-data mit Zusatzgruppe lpadmin -- kein root noetig.
# ---------------------------------------------------------------------
set -uo pipefail

PB_ROOT="${PB_ROOT:-/var/www/html}"
PB_CONFIG="${PB_CONFIG:-/opt/photobooth-addons/lib/photobooth-config.php}"
TAKT="${TAKT:-2}"               # Sekunden zwischen zwei Blicken in die Warteschlange

export LC_ALL=C                 # feste Sprache, damit die Textausgaben stabil bleiben

melde() { echo "$*"; }          # landet im Journal (journalctl -u photobooth-printer-watch)

pb_get() { php "$PB_CONFIG" "$PB_ROOT" --get "$1" 2>/dev/null; }

# Einstellungen nur neu lesen, wenn sich die Photobooth-Konfiguration geaendert hat
cfg_stempel=""
AKTIV=1
DRUCKER="${DRUCKER:-}"
einstellungen_lesen() {
    local stempel
    stempel=$(stat -c '%i %s %Y' "$PB_ROOT/config/my.config.inc.php" 2>/dev/null || echo fehlt)
    [ "$stempel" = "$cfg_stempel" ] && return
    cfg_stempel="$stempel"
    local wert befehl name
    wert=$(pb_get print.auto_resume) || wert=1
    [ "$wert" = "0" ] && AKTIV=0 || AKTIV=1
    befehl=$(pb_get commands.print) || befehl=""
    name=$(printf '%s\n' "$befehl" | sed -nE 's/.*(^|[[:space:]])-[dP][[:space:]]*([^[:space:]]+).*/\2/p')
    [ -z "$name" ] && name=$(lpstat -d 2>/dev/null | sed -n 's/^system default destination: //p')
    if [ -n "$name" ] && [ "$name" != "$DRUCKER" ]; then
        DRUCKER="$name"
        hoechste=$(auftrags_nummern | tail -1); hoechste=${hoechste:-0}
    fi
    melde "Einstellungen: automatisch fortsetzen=$([ $AKTIV = 1 ] && echo an || echo aus), Drucker=${DRUCKER:-unbekannt}"
}

# Auftragsnummern in der Warteschlange, aufsteigend
auftrags_nummern() {
    lpstat -o "$DRUCKER" 2>/dev/null | awk '{print $1}' | awk -F- '{print $NF}' | sort -n
}

# Numerischer Druckerzustand: 3=Leerlauf  4=druckt  5=angehalten
drucker_zustand() {
    lpoptions -p "$DRUCKER" 2>/dev/null | tr ' ' '\n' | sed -n 's/^printer-state=//p'
}

# Nimmt die Warteschlange ueberhaupt noch Auftraege an?
lehnt_ab() {
    lpstat -a "$DRUCKER" 2>/dev/null | grep -q "not accepting"
}

hoechste=0
einstellungen_lesen
hoechste=$(auftrags_nummern | tail -1)
hoechste=${hoechste:-0}
melde "gestartet (Drucker=${DRUCKER:-unbekannt}, Takt=${TAKT}s, hoechste bekannte Auftragsnummer=$hoechste)"

# Ohne Annahme neuer Auftraege gaebe es nie wieder einen Ausloeser --
# das waere eine Sackgasse, aus der sich die Box nicht selbst befreit.
if [ "$AKTIV" = 1 ] && [ -n "$DRUCKER" ] && lehnt_ab; then
    cupsaccept "$DRUCKER" 2>/dev/null && melde "Warteschlange nahm keine Auftraege an -- wieder geoeffnet"
fi

while :; do
    sleep "$TAKT"
    einstellungen_lesen
    [ -z "$DRUCKER" ] && continue

    mapfile -t nummern < <(auftrags_nummern)
    [ "${#nummern[@]}" -eq 0 ] && continue          # Warteschlange leer

    neueste="${nummern[-1]}"

    # CUPS wurde neu gestartet und zaehlt wieder von vorn
    if [ "$neueste" -lt "$hoechste" ]; then
        melde "Auftragsnummern zurueckgesprungen ($hoechste -> $neueste), Merker angepasst"
        hoechste=$(( neueste - 1 ))
        continue
    fi

    [ "$neueste" -le "$hoechste" ] && continue      # nichts Neues

    hoechste="$neueste"                             # neuer Auftrag ist da

    [ "$AKTIV" = 1 ] || continue                    # in Photobooth ausgeschaltet

    # Drucker laeuft normal? Dann nicht eingreifen. Ein Selphy-Druck
    # dauert rund 50 Sekunden -- ohne diese Pruefung wuerde ein zweiter
    # Ausloeser den gerade laufenden Druck abschiessen.
    [ "$(drucker_zustand)" != "5" ] && continue

    # Drucker ist angehalten: alles ausser dem neuesten Auftrag verwerfen,
    # sonst kaeme nach dem Papierwechsel der halbe Abend auf einmal heraus.
    verworfen=0
    for nr in "${nummern[@]}"; do
        [ "$nr" = "$neueste" ] && continue
        cancel "${DRUCKER}-${nr}" 2>/dev/null && verworfen=$(( verworfen + 1 ))
    done

    cupsaccept "$DRUCKER" 2>/dev/null
    if cupsenable "$DRUCKER" 2>/dev/null; then
        melde "Auftrag $neueste eingegangen, Drucker war angehalten -> fortgesetzt (${verworfen} aeltere verworfen)"
    else
        melde "FEHLER: cupsenable fuer $DRUCKER fehlgeschlagen"
    fi
done
