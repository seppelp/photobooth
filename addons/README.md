# Fotobox-Erweiterungen für Photobooth

Dieser Fork (Branch `fotobox`) ergänzt [PhotoboothProject/photobooth](https://github.com/PhotoboothProject/photobooth)
um Funktionen für den Einsatz als mobile Fotobox mit schwachem Netz. Alles ist über das Photobooth-Adminpanel
einstellbar; die Zusatzdienste lesen die Einstellungen **live** – nach einer Änderung ist kein Import und kein Neustart nötig.

| Funktion | Einstellung im Adminpanel | Standard | Dienst |
|---|---|---|---|
| Fotos im Hintergrund hochladen (Warteschlange, übersteht Netzausfall und Neustart) | FTP-Server → *Im Hintergrund hochladen* | **an** | `photobooth-upload`, `photobooth-watch` |
| Angehaltene Druckerwarteschlange beim nächsten Auftrag fortsetzen (z. B. SELPHY nach Papierende) | Drucken → *Angehaltene Druckerwarteschlange automatisch fortsetzen* | **an** | `photobooth-printer-watch` |
| Druck-Knöpfe nur anbieten, solange der (USB-)Drucker angeschlossen ist | Drucken → *Drucken nur anbieten, wenn der Drucker angeschlossen ist* | **an** | `api/printerStatus.php` + `resources/fotobox/printer-availability.js` |
| Fernsteuerung über einen Heimserver (Einstellungen, „Neue Feier starten“) | Fernsteuerung → … | aus | `photobooth-agent` |
| Kamera-Wrapper (go2rtc anhalten, gphoto2 auslösen) | Befehle → Aufnahme: `capture %s` | – | `/usr/local/bin/capture` |

Änderungen am Photobooth-Kern sind bewusst klein gehalten (Schema, Adminpanel-Felder, Übersetzungen de/en und eine
Weiche in `api/applyEffects.php`), damit sich Upstream-Updates leicht übernehmen lassen.

## Aufbau

```
addons/
├── install.sh            Installation/Update aller Dienste (beliebig oft ausführbar)
├── lib/photobooth-config.php   liest die Photobooth-Konfiguration (mit Standardwerten) ohne boot.php
├── async-upload/         Upload-Warteschlange + Ordnerwächter (Python, nur Standardbibliothek; SFTP: paramiko)
├── printer-watch/        Druckerwächter (Bash, nur CUPS-Befehle)
├── camera/capture        Aufnahme-Wrapper
└── remote/
    ├── agent/            läuft auf der Box (Python) + PHP-Helfer export/apply/reset
    └── server/           Webseite mit Login (Node 24, ohne Abhängigkeiten, Docker)
```

Alle Dienste laufen als Webserver-Benutzer (`www-data`) mit systemd-Härtung (`ProtectSystem=strict`, nur nötige
Schreibpfade). Kein Dienst braucht root.

## Installation auf der Box

```bash
# 1. Photobooth auf den Fork umstellen (als Besitzer des Web-Verzeichnisses)
sudo -u www-data git -C /var/www/html fetch https://github.com/seppelp/photobooth.git fotobox
sudo -u www-data git -C /var/www/html checkout -B fotobox FETCH_HEAD

# 2. Dienste installieren / aktualisieren
sudo bash /var/www/html/addons/install.sh                          # nur Upload, Drucker, Kamera
sudo bash /var/www/html/addons/install.sh --enable-ftp \
     --gallery-url https://fotos.example.net \
     --remote-url https://photobooth.local.example.net --remote-ip 192.0.2.15 \
     --token-file ~/box-token --kiosk                               # alles inkl. Fernsteuerung + Kiosk
```

Der Installer

- sperrt `addons/` im Apache (es liegt im Web-Verzeichnis; jede PHP-Datei verweigert außerdem HTTP-Aufrufe),
- kopiert die Programme nach `/opt/photobooth-addons` bzw. `/opt/photobooth-upload`,
- stellt eine vorhandene Uploader-Konfiguration auf Live-Einstellungen um (Sicherung `config.json.vor-umstellung-DATUM`),
- ersetzt den früheren Benutzerdienst `selphy-wach` durch `photobooth-printer-watch`,
- setzt nur die per Option verlangten Photobooth-Einstellungen (vorher Sicherung in `/var/lib/photobooth-agent/config-backups`),
- mit `--kiosk [BENUTZER]`: keine Absturz-/Update-Fenster vor den Gästen (apport, whoopsie, update-notifier) und keine
  Kamera-Einbindung durch den Desktop (gvfs-gphoto2, sonst „Could not claim the USB device“),
- richtet die Dienste ein und zeigt ihren Zustand.

Update später: Schritt 1 und 2 erneut ausführen (Schritt 2 ohne Optionen genügt).

## Betrieb

```bash
journalctl -u photobooth-upload -u photobooth-watch -u photobooth-printer-watch -u photobooth-agent -f
sudo -u www-data photobooth-upload status          # Warteschlange, Ziel, an/aus
sudo -u www-data photobooth-upload check           # Testdatei hochladen und wieder löschen
sudo -u www-data photobooth-upload retry           # Wartezeiten nach längerer Störung zurücksetzen
```

**Veranstaltungswechsel:** über die Fernsteuerung („Neue Feier starten“) oder im Adminpanel FTP → Ordner/Titel und
QR-Code anpassen. Der Uploader übernimmt das sofort; bereits wartende Fotos behalten ihr altes Ziel. Fotos, die beim
Wechsel schon auf der Box liegen, gelten für das neue Ziel als Bestand und werden dort nicht hochgeladen.

## Entwicklung

```bash
(cd addons/async-upload/tests && python3 -m unittest)             # FTP-/SFTP-Integration: pip install pyftpdlib paramiko
(cd addons/async-upload/tests && PHOTOBOOTH_SOURCE=$PWD/../../.. python3 -m unittest test_import)   # braucht php-cli
(cd addons/remote/agent && python3 -m unittest test_agent)
(cd addons/remote/server && node --test test/*.test.ts)
```

Upstream übernehmen: `git fetch upstream && git rebase upstream/dev` (Konflikte sind nur in den vier Kerndateien zu erwarten).
