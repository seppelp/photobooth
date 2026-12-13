# fotobox-setup – Fotobox aus einem Profil einrichten

Macht aus einem frischen **Ubuntu 24.04 (Desktop)** eine fertige Fotobox und hält sie danach mit einem Profil
in Einklang. Das Profil (`fotobox.toml` + Snapshot) liegt in einem **privaten** Repo, Vorlage: `profil-vorlage/`.

| Befehl | Was passiert |
|---|---|
| `sudo python3 fotobox_setup.py install PROFIL` | Pakete (Apache, PHP 8.3, Node 20, gphoto2, CUPS/Gutenprint), Photobooth aus diesem Fork bauen, Profil-Dateien, Drucker, Kiosk (Firefox, Auto-Login), Fotobox-Dienste, Einstellungen, Kamera. Fragt FTP- und Admin-Passwort. |
| `sudo python3 fotobox_setup.py apply PROFIL` | nur Einstellungen/Drucker/Kamera aus dem Profil auf die laufende Box anwenden |
| `sudo python3 fotobox_setup.py snapshot ZIEL` | Photobooth-Konfiguration **ohne Passwörter**, eigene Bilder und Drucker-PPD sichern |
| `sudo python3 fotobox_setup.py kamera-messen` | 3 Testfotos, misst die Auslösezeit, schlägt `ausloese_vorlauf_ms` vor |
| `python3 fotobox_setup.py plan PROFIL` | zeigt nur, welche Photobooth-Einstellungen das Profil setzt |

Alles ist beliebig oft ausführbar. Photobooth-Updates danach über `../update-photobooth.sh`.

**Kamera-Vorlagen** (`kameras/*.toml`) beschreiben je Modell Aufnahmebefehl, Auslöse-Vorlauf und gphoto2-Einstellungen
mit Erklärung. Das Profil wählt die Vorlage und kann einzelne Werte überschreiben.

**Auslöse-Vorlauf** (`kamera.ausloese_vorlauf_ms`): Die Aufnahme startet so viele Millisekunden vor Countdown-Ende,
dass der Kamera-Klick genau auf die „0“ fällt. Klick zu spät → erhöhen, zu früh → verringern. Mit manuellem Fokus
bleibt die Zeit konstant.
