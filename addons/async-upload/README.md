# Hintergrund-Upload (photobooth-upload, photobooth-watch)

Ersetzt den blockierenden FTP-/SFTP-Upload von Photobooth durch eine dauerhafte lokale Warteschlange. Die Aufnahme
wartet nie auf das Netz. Eingeschaltet ist das, wenn in Photobooth **FTP-Upload** an ist und **Im Hintergrund hochladen**
(`ftp.async`, Standard an); dann überspringt `api/applyEffects.php` den eingebauten Upload.

## Ablauf

1. `photobooth-watch` sieht jede Sekunde in `data/images` und `data/thumbs`. Ist ein Foto samt Thumbnail fünf Sekunden
   unverändert, reiht er eine Kopie ein (`photobooth-upload enqueue`). Das Ziel wird dabei festgehalten.
2. `photobooth-upload worker` arbeitet die Warteschlange ab (SQLite in `/var/lib/photobooth-upload`): erst das Foto, dann
   das Thumbnail, jeweils unter temporärem Namen und danach umbenannt. Fehler werden unbegrenzt wiederholt
   (5 s, 10 s, 20 s … höchstens 5 min). Nach dem ersten Foto legt er `config.inc.php` und `index.php` der Galerie an.
3. Zugang, Zielordner (`/<Basisordner>/<Ordner>/<Titel als Slug>`) und Galerievorlage kommen **live aus Photobooth**
   (`import-photobooth.php --live`). Gelesen wird nur, wenn sich `config/my.config.inc.php` ändert. Ist die neue
   Konfiguration fehlerhaft, bleibt die letzte gültige aktiv.

Verhalten bei Änderungen im Adminpanel:

- Upload ausgeschaltet → Wächter und Worker pausieren; die Warteschlange bleibt erhalten.
- Neues Ziel (Ordner/Titel/Zugang) → wartende Fotos gehen weiter an ihr altes Ziel; Fotos, die schon auf der Box lagen,
  gelten für das neue Ziel als Bestand.
- Server, Protokoll, Port oder Benutzer gewechselt → Aufträge für den alten Zugang werden zurückgehalten
  (vorher die Warteschlange leer laufen lassen).

## Konfiguration `/etc/photobooth-upload/config.json`

Enthält mit `"source": "photobooth"` nur noch lokale Werte (siehe `config.example.json`): Pfade, `network_timeout`,
`poll_seconds`, `reserve_free_mb`, `gallery.enabled` sowie `remote.passive`, `remote.known_hosts`, `remote.key_file`
(SFTP). Ohne `source` arbeitet der Uploader wie früher mit vollständig statischer Konfiguration
(`photobooth-upload configure /var/www/html` importiert dann einmalig).

SFTP: `python3-paramiko`, Hostschlüssel in `/etc/photobooth-upload/known_hosts` (unbekannte Schlüssel werden abgelehnt).

## Befehle (als www-data)

| Befehl | Zweck |
|---|---|
| `photobooth-upload status [--json]` | an/aus, Ziel, wartende Aufträge, letzte Fehler |
| `photobooth-upload check` | Testdatei in `images/` und `thumbs/` hochladen, umbenennen, löschen |
| `photobooth-upload retry` | alle Wartezeiten sofort fällig machen |
| `photobooth-upload enqueue DATEI.jpg [--force]` | ein Foto gezielt (erneut) einreihen |
| `photobooth-upload enqueue-all` | alle vorhandenen Fotos an das **aktuelle** Ziel nachreichen |

## Grenzen

- Einzelbilder und Collagen mit gleichnamigem Thumbnail; Videos/GIFs werden nicht hochgeladen.
- Offline brauchen die Kopien zusätzlich Platz; bei zu wenig Platz bleibt das Original erhalten und das Einreihen
  wird beim nächsten Durchlauf wiederholt.
- Lokales Löschen wird nicht auf den Server übertragen.
- Der Server muss `rename` unterstützen (SFTP: `posix-rename` zum Ersetzen vorhandener Dateien).
