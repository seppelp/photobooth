# Kamera-Vorlagen

Eine Datei pro Kameramodell. Das Box-Profil verweist mit `kamera.vorlage = "<dateiname ohne .toml>"` darauf.
Neue Kamera: Datei kopieren, `name`, `usb_id` (aus `lsusb`) und `[gphoto2]` anpassen, dann auf der Box
`sudo fotobox-setup kamera-messen` ausführen und `ausloese_vorlauf_ms` nach dem Vorschlag eintragen.
