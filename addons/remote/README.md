# Fernsteuerung

Einstellungen der Fotobox und „Neue Feier starten“ über eine Webseite mit Login. Die Box ist nie von außen erreichbar:
Sie **fragt selbst nach** (Standard alle 30 s, bei laufendem Auftrag alle 10 s), z. B. über das VPN eines Mobilfunk-Routers.

```
Browser ──Login──▶ server/ (Docker, hinter Reverse-Proxy, nur intern)
                         ▲  POST /api/box/poll | export | jobs/<id>   (Bearer-Token)
Fotobox ── agent/photobooth_agent.py (systemd, www-data) ── php export/apply/reset.php
```

## Einstellungen auf der Box (Adminpanel → Fernsteuerung)

| Einstellung | Bedeutung |
|---|---|
| Fernsteuerung einschalten | ohne das fragt der Agent nicht nach |
| Adresse des Servers | `https://host` |
| Feste IP-Adresse (optional) | wenn das Netz der Box den Namen nicht kennt: Verbindung zu dieser IP, Zertifikat weiter auf den Namen geprüft (ersetzt einen `/etc/hosts`-Eintrag) |
| Abfrage-Intervall | Standard 30 s |
| Ruhezeit | Änderungen warten, bis so lange kein Foto/Druck war (Standard 60 s, 0 = sofort) |
| Archiv aufbewahren | Tage, Standard 365 |

Diese Werte lassen sich **nur an der Box** ändern (Schutz vor Aussperren). Das Token steht nicht in der Photobooth-
Konfiguration (die ist für alle lesbar), sondern in `/etc/photobooth-agent/token` (root:www-data 0640).

## Was der Agent darf – und sonst nichts

- **Einstellungen ändern**: nur Namen, die das Adminpanel kennt, gespeichert über dessen eigene Logik
  (`api/admin.php`, type=config, inkl. Schema-Prüfung). Vorher Sicherung von `my.config.inc.php` (30 Stück in
  `/var/lib/photobooth-agent/config-backups`), danach Prüfung der Startseite, sonst Rücksprung. Ändern sich Ordner oder
  Titel, setzt er die QR-Adresse auf *Galerie-Adresse (FTP → Webseite) + Ordner + Titel-Slug + /*.
- **Neue Feier starten**: Upload-Warteschlange abwarten → Ruhezeit abwarten → Fotos nach
  `/srv/fotobox-archiv/<Datum>_<alte-feier>/` **verschieben** (+ Datenbanken, Config-Kopie, `info.json`) →
  Photobooth-Reset (Medien, Druck-, Mail-Datenbank; nie die Config) → neuen Namen/Ordner/QR setzen → Test-Upload.
- Archive älter als die eingestellte Dauer löscht er selbst.
- Unbekannte Photobooth-Version → er schreibt nichts (`known_photobooth_versions` in `/etc/photobooth-agent/config.json`).

## Server

Node 24 ohne Abhängigkeiten. Login (scrypt, Sitzungs-Cookie HttpOnly/SameSite=Strict, Login-Bremse), CSRF-Header +
Origin-Prüfung, CSP ohne Inline. Das Box-Token liegt nur als SHA-256 auf dem Server. Passwörter aus Photobooth verlassen
die Box nie; neu gesetzte stehen nur bis zum Abschluss des Auftrags auf dem Server.

```bash
cp server/deploy/docker-compose.yml <stacks>/photobooth-remote/ && rsync -a server/ <stacks>/photobooth-remote/app/
echo PBR_HOST=photobooth.local.example.net > <stacks>/photobooth-remote/.env
docker compose up -d --build
docker exec -it photobooth-remote node src/cli.ts user add <name>   # Passwort wird verdeckt abgefragt
docker exec -it photobooth-remote node src/cli.ts box-token         # Token für die Box (nur einmal sichtbar)
```

Lokal: `DATA_DIR=/tmp/pbr AUTH=off node server/src/server.ts` → http://localhost:8098
