#!/usr/bin/env python3
"""fotobox-setup – eine Fotobox aus einem Profil (fotobox.toml) einrichten, anpassen und sichern.

  sudo python3 fotobox_setup.py install  PROFIL  frisches Ubuntu 24.04 komplett einrichten
  sudo python3 fotobox_setup.py apply    PROFIL  Profil auf die laufende Box anwenden
  sudo python3 fotobox_setup.py snapshot ZIEL    Stand der Box ohne Passwörter als Profil-Dateien sichern
  sudo python3 fotobox_setup.py kamera-messen    Auslösezeit der Kamera messen (macht 3 Testfotos)
       python3 fotobox_setup.py plan     PROFIL  nur zeigen, welche Photobooth-Einstellungen gesetzt würden

PROFIL ist ein Ordner mit fotobox.toml, optional photobooth-config.php (Snapshot ohne Passwörter),
dateien/ (eigene Bilder, Logos) und drucker/<Name>.ppd. Alles idempotent; Passwörter werden abgefragt.
Nur Python-Standardbibliothek (tomllib ab Python 3.11).
"""
import argparse
import datetime as dt
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

ROOT = Path("/var/www/html")
REPO = "https://github.com/seppelp/photobooth.git"
HERE = Path(__file__).resolve().parent
NODE_MIN = (20, 15)
APT_PACKAGES = [
    "apache2", "libapache2-mod-php8.3", "php8.3", "php8.3-cli", "php8.3-gd", "php8.3-xml", "php8.3-zip",
    "php8.3-mbstring", "php8.3-curl", "gphoto2", "libimage-exiftool-perl", "python3", "python3-paramiko",
    "rsync", "udisks2", "git", "jq", "curl", "ca-certificates", "gnupg", "cups", "printer-driver-gutenprint",
    "v4l-utils", "ffmpeg", "bc",
]
SUDOERS = {
    "020_www-data-shutdown": "# Photobooth: Neustart/Herunterfahren aus dem Adminpanel\nwww-data ALL=(ALL) NOPASSWD: /sbin/shutdown\n",
    "020_www-data-systemctl": "# Photobooth: Live-Vorschau (go2rtc) vor der Aufnahme anhalten\n"
                              "www-data ALL=(ALL) NOPASSWD: /usr/bin/systemctl start go2rtc.service, /usr/bin/systemctl stop go2rtc.service\n",
}


def say(msg):
    print("\033[1m==> %s\033[0m" % msg, flush=True)


def warn(msg):
    print("\033[33m!!  %s\033[0m" % msg, file=sys.stderr, flush=True)


def die(msg):
    print("\033[31mFEHLER: %s\033[0m" % msg, file=sys.stderr)
    sys.exit(1)


def run(cmd, check=True, user=None, input=None, cwd=None, env=None, quiet=False):
    if user:
        cmd = ["runuser", "-u", user, "--", "env", "HOME=" + os.path.expanduser("~" + user)] + list(cmd)
    r = subprocess.run(cmd, input=input, text=True, capture_output=quiet, cwd=cwd, env=env)
    if check and r.returncode:
        die("Befehl fehlgeschlagen (%d): %s%s" % (r.returncode, " ".join(cmd), ("\n" + r.stderr[-500:]) if quiet and r.stderr else ""))
    return r


def out(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


# ---------------------------------------------------------------------------------------------
# Profil
# ---------------------------------------------------------------------------------------------
def load_profile(folder):
    folder = Path(folder)
    f = folder / "fotobox.toml"
    if not f.is_file():
        die("Kein Profil: %s fehlt" % f)
    with f.open("rb") as stream:
        prof = tomllib.load(stream)
    cam_name = prof.get("kamera", {}).get("vorlage", "")
    cam = {}
    if cam_name:
        cf = HERE / "kameras" / (cam_name + ".toml")
        if not cf.is_file():
            die("Kamera-Vorlage %s fehlt (%s)" % (cam_name, cf))
        with cf.open("rb") as stream:
            cam = tomllib.load(stream)
    prof["_kamera_vorlage"] = cam
    prof["_ordner"] = folder
    return prof


def photobooth_changes(prof):
    """Profil → Photobooth-Einstellungen (Namen wie im Adminpanel). Rein, ohne Seiteneffekte (testbar)."""
    c = {}
    cam = prof.get("_kamera_vorlage", {})
    k = prof.get("kamera", {})
    befehl = k.get("aufnahme_befehl", cam.get("aufnahme_befehl"))
    if befehl:
        c["commands[take_picture]"] = befehl
        c["commands[take_custom]"] = befehl
    lead = k.get("ausloese_vorlauf_ms", cam.get("ausloese_vorlauf_ms"))
    if lead is not None:
        c["picture[capture_lead_ms]"] = int(lead)
    cd = prof.get("countdown", {})
    if "sekunden" in cd:
        c["picture[cntdwn_time]"] = int(cd["sekunden"])
    if "laecheln_ms" in cd:
        c["picture[cheese_time]"] = int(cd["laecheln_ms"])
    v = prof.get("vorschau", {})
    if v:
        quelle = v.get("quelle", "usb-webcam")
        if quelle not in ("usb-webcam", "keine"):
            die("vorschau.quelle muss usb-webcam oder keine sein")
        c["preview[mode]"] = "device_cam" if quelle == "usb-webcam" else "none"
        if "spiegeln" in v:
            c["preview[flip]"] = "flip-horizontal" if v["spiegeln"] else "off"
        if "bis_zur_aufnahme" in v:
            c["preview[stop_time]"] = 0 if v["bis_zur_aufnahme"] else 2
    d = prof.get("drucker", {})
    if d:
        if "befehl" in d:
            c["commands[print]"] = d["befehl"]
        if "drucken_erlauben" in d:
            c["print[from_result]"] = bool(d["drucken_erlauben"])
            c["print[from_gallery]"] = bool(d["drucken_erlauben"])
        if "nur_wenn_angeschlossen" in d:
            c["print[only_when_connected]"] = bool(d["nur_wenn_angeschlossen"])
        if "automatisch_fortsetzen" in d:
            c["print[auto_resume]"] = bool(d["automatisch_fortsetzen"])
    u = prof.get("upload", {})
    if u:
        c["ftp[enabled]"] = bool(u.get("aktiv", False))
        c["ftp[async]"] = bool(u.get("im_hintergrund", True))
        c["ftp[type]"] = "ftp"
        for key, name in (("server", "baseURL"), ("port", "port"), ("benutzer", "username")):
            if key in u:
                c["ftp[%s]" % name] = u[key]
        if "verschluesselt" in u:
            c["ftp[tls]"] = bool(u["verschluesselt"])
        if u.get("galerie_url"):
            if not str(u["galerie_url"]).startswith("https://"):
                die("upload.galerie_url muss mit https:// beginnen")
            c["ftp[website]"] = str(u["galerie_url"]).rstrip("/")
    f = prof.get("fernsteuerung", {})
    if f:
        c["remotecontrol[enabled]"] = bool(f.get("aktiv", False))
        if f.get("server"):
            c["remotecontrol[server_url]"] = str(f["server"]).rstrip("/")
        c["remotecontrol[server_ip]"] = str(f.get("ip", ""))
    return c


# ---------------------------------------------------------------------------------------------
# Bausteine
# ---------------------------------------------------------------------------------------------
def require_root():
    if os.geteuid() != 0:
        die("Bitte mit sudo ausführen")


def check_os():
    rel = Path("/etc/os-release").read_text() if Path("/etc/os-release").exists() else ""
    if 'VERSION_ID="24.04"' not in rel or "ID=ubuntu" not in rel:
        warn("Getestet ist Ubuntu 24.04 – dieses System weicht ab, weiter auf eigenes Risiko")


def node_ok():
    m = re.match(r"v(\d+)\.(\d+)", out(["node", "--version"]).strip())
    return bool(m) and (int(m.group(1)), int(m.group(2))) >= NODE_MIN


def install_packages():
    say("Pakete")
    missing = [p for p in APT_PACKAGES if "install ok installed" not in out(["dpkg-query", "-W", "-f=${Status}", p])]
    if missing:
        run(["apt-get", "update", "-q"])
        run(["apt-get", "install", "-y", "-q"] + missing, env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
    else:
        print("   alles vorhanden")
    if not node_ok():
        say("Node.js 20 (NodeSource; Ubuntu 24.04 bringt nur 18)")
        os.makedirs("/etc/apt/keyrings", exist_ok=True)
        key = run(["curl", "-fsSL", "https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key"], quiet=True).stdout
        run(["gpg", "--dearmor", "--yes", "-o", "/etc/apt/keyrings/nodesource.gpg"], input=key)
        Path("/etc/apt/sources.list.d/nodesource.list").write_text(
            "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_20.x nodistro main\n")
        run(["apt-get", "update", "-q"])
        run(["apt-get", "install", "-y", "-q", "nodejs"])
    print("   Node %s, PHP %s" % (out(["node", "--version"]).strip(), out(["php", "-r", "echo PHP_VERSION;"]).strip()))


def setup_users(prof):
    say("Benutzer und Gruppen")
    for g in ("plugdev", "video", "lp", "lpadmin"):
        run(["gpasswd", "-a", "www-data", g], check=False, quiet=True)
    user = prof.get("box", {}).get("benutzer")
    if user and out(["id", "-u", user]).strip():
        for g in ("www-data", "lpadmin", "plugdev"):
            run(["gpasswd", "-a", user, g], check=False, quiet=True)
    for name, content in SUDOERS.items():
        p = Path("/etc/sudoers.d") / name
        tmp = p.with_suffix(".tmp")
        tmp.write_text(content)
        os.chmod(tmp, 0o440)
        if run(["visudo", "-cf", str(tmp)], check=False, quiet=True).returncode:
            tmp.unlink()
            die("sudoers-Datei %s ungültig" % name)
        os.replace(tmp, p)


def install_photobooth(prof):
    branch = prof.get("box", {}).get("photobooth_branch", "fotobox")
    if (ROOT / ".git").is_dir() and (ROOT / "vendor" / "autoload.php").is_file():
        say("Photobooth ist schon installiert (Updates: addons/update-photobooth.sh)")
        return
    say("Photobooth aus dem Fork (%s) installieren und bauen" % branch)
    if ROOT.exists() and any(ROOT.iterdir()):
        keep = ROOT.with_name("html-vor-fotobox-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
        os.rename(ROOT, keep)
        print("   vorhandenes %s nach %s verschoben" % (ROOT, keep))
    ROOT.mkdir(parents=True, exist_ok=True)
    shutil.chown(ROOT, "www-data", "www-data")
    shutil.chown(ROOT.parent, "www-data", "www-data")  # npm/composer-Cache unter /var/www
    run(["git", "clone", "-q", "--branch", branch, REPO, str(ROOT)], user="www-data")
    run(["php", "bin/composer", "install", "--no-dev", "--no-interaction", "--no-progress", "--optimize-autoloader"], user="www-data", cwd=ROOT)
    run(["npm", "ci", "--no-audit", "--no-fund", "--loglevel=error"], user="www-data", cwd=ROOT)
    run(["npx", "gulp"], user="www-data", cwd=ROOT, quiet=True)
    if not (ROOT / "resources/js/core.js").is_file():
        die("Build unvollständig (resources/js/core.js fehlt)")


def restore_profile_files(prof, overwrite_config=False):
    folder = prof["_ordner"]
    say("Profil-Dateien übernehmen")
    snap = folder / "photobooth-config.php"
    target = ROOT / "config" / "my.config.inc.php"
    if snap.is_file() and (overwrite_config or not target.exists()):
        (ROOT / "config").mkdir(exist_ok=True)
        shutil.copy2(snap, target)
        shutil.chown(target, "www-data", "www-data")
        print("   Photobooth-Konfiguration aus dem Profil (ohne Passwörter)")
    elif snap.is_file():
        print("   vorhandene Photobooth-Konfiguration bleibt (überschreiben: --config-ueberschreiben)")
    files = folder / "dateien"
    if files.is_dir():
        for src in files.rglob("*"):
            if src.is_file():
                dst = ROOT / src.relative_to(files)
                dst.parent.mkdir(parents=True, exist_ok=True)
                if not dst.exists() or dst.read_bytes() != src.read_bytes():
                    shutil.copy2(src, dst)
                    print("   %s" % src.relative_to(files))
        run(["chown", "-R", "www-data:www-data", str(ROOT / "private")], check=False, quiet=True)


def setup_printer(prof):
    d = prof.get("drucker", {})
    name = d.get("name")
    if not name:
        return
    say("Drucker %s" % name)
    if subprocess.run(["lpstat", "-p", name], capture_output=True).returncode == 0:
        print("   Warteschlange vorhanden")
    else:
        ppd = prof["_ordner"] / "drucker" / (name + ".ppd")
        model_rx = re.compile(re.escape(d.get("modell", "")), re.I)
        uri = next((l.split()[1] for l in out(["lpinfo", "-v"]).splitlines()
                    if len(l.split()) > 1 and "usb" in l.split()[1] and d.get("modell") and
                    model_rx.search(l.replace("-", " ").replace("%20", " ")) ), "")
        if not uri:
            warn("Drucker nicht am USB gefunden – Warteschlange später mit „apply“ anlegen (Drucker einschalten)")
            return
        cmd = ["lpadmin", "-p", name, "-E", "-v", uri]
        if ppd.is_file():
            cmd += ["-P", str(ppd)]
        else:
            m = next((l.split()[0] for l in out(["lpinfo", "-m"]).splitlines() if model_rx.search(l) and "gutenprint" in l), "")
            if not m:
                warn("Kein Gutenprint-Treiber für %s gefunden" % d.get("modell"))
                return
            cmd += ["-m", m]
        run(cmd)
        print("   angelegt: %s" % uri)
    run(["lpadmin", "-d", name], check=False, quiet=True)
    run(["cupsenable", name], check=False, quiet=True)
    run(["cupsaccept", name], check=False, quiet=True)


def setup_kiosk(prof):
    k = prof.get("kiosk", {})
    if not k.get("aktiv"):
        return
    say("Kiosk")
    url = k.get("url", "http://localhost")
    # MOZ_USE_XINPUT2=1: Firefox unter X11 wertet Touch sonst nur als Maus aus – Wischen scrollt dann nicht (z. B. Galerie)
    Path("/etc/xdg/autostart/photobooth.desktop").write_text(
        "[Desktop Entry]\nVersion=1.3\nType=Application\nName=Photobooth\nExec=env MOZ_USE_XINPUT2=1 firefox --kiosk %s\n"
        "Icon=%s/resources/img/favicon-96x96.png\nStartupNotify=false\nTerminal=false\n" % (url, ROOT))
    user = prof.get("box", {}).get("benutzer")
    gdm = Path("/etc/gdm3/custom.conf")
    if user and gdm.is_file():
        s = gdm.read_text()
        s = re.sub(r"(?m)^#?\s*AutomaticLoginEnable\s*=.*$", "AutomaticLoginEnable=true", s)
        s = re.sub(r"(?m)^#?\s*AutomaticLogin\s*=.*$", "AutomaticLogin=%s" % user, s)
        if "AutomaticLogin=" not in s:
            s = s.replace("[daemon]", "[daemon]\nAutomaticLoginEnable=true\nAutomaticLogin=%s" % user, 1)
        gdm.write_text(s)
        print("   automatische Anmeldung: %s" % user)
    elif user:
        warn("gdm3 nicht gefunden – automatische Anmeldung bitte im Display-Manager einstellen")


def install_addons(prof, token_file=None):
    say("Fotobox-Dienste (addons/install.sh)")
    f = prof.get("fernsteuerung", {})
    u = prof.get("upload", {})
    cmd = ["bash", str(ROOT / "addons" / "install.sh")]
    if prof.get("kiosk", {}).get("aktiv") and prof.get("box", {}).get("benutzer"):
        cmd += ["--kiosk", prof["box"]["benutzer"]]
    if token_file:
        cmd += ["--token-file", token_file]
    if f.get("aktiv") and f.get("server"):
        cmd += ["--remote-url", f["server"].rstrip("/")]
        if f.get("ip"):
            cmd += ["--remote-ip", f["ip"]]
    if u.get("galerie_url"):
        cmd += ["--gallery-url", u["galerie_url"].rstrip("/")]
    run(cmd)


def apply_settings(prof, secrets=None):
    changes = photobooth_changes(prof)
    changes.update(secrets or {})
    say("Photobooth-Einstellungen aus dem Profil (%d)" % len(changes))
    helper = ROOT / "addons" / "remote" / "agent" / "php" / "apply.php"
    backup_dir = Path("/var/lib/photobooth-agent/config-backups")
    cfg = ROOT / "config" / "my.config.inc.php"
    if cfg.is_file():
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cfg, backup_dir / ("my.config.inc.php.%s-setup" % dt.datetime.now().strftime("%Y%m%d-%H%M%S")))
    r = run(["php", str(helper), str(ROOT), "--local"], user="www-data", input=json.dumps({"changes": changes}), check=False, quiet=True)
    try:
        res = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        die("apply.php ohne Antwort: " + (r.stderr or r.stdout)[-400:])
    if res.get("status") != "success":
        die("Einstellungen nicht übernommen: " + res.get("message", ""))
    for name in sorted(n for n in changes if n not in (secrets or {})):
        print("   %-32s = %r" % (name, changes[name]))
    if secrets:
        print("   + %d Passwort/Passwörter gesetzt" % len(secrets))


def camera_settings(prof):
    cam = prof.get("_kamera_vorlage", {})
    if not cam:
        return
    say("Kamera %s" % cam.get("name", ""))
    usb = cam.get("usb_id", "")
    if usb and usb not in out(["lsusb"]):
        warn("Kamera nicht am USB (%s) – Kamera-Einstellungen beim nächsten „apply“" % usb)
        return
    for key, idx in cam.get("gphoto2", {}).items():
        r = run(["gphoto2", "--set-config-index", "%s=%s" % (key, idx)], check=False, quiet=True)
        print("   %s = %s %s" % (key, idx, "ok" if r.returncode == 0 else "FEHLER: " + r.stderr.strip()[-120:]))
    for titel, text in cam.get("hinweise", {}).items():
        print("   Hinweis (%s): %s" % (titel, " ".join(text.split())))


def ask_secrets(prof, interactive):
    """Passwörter, die das Profil nicht enthält, abfragen (nur wenn sie noch nicht gesetzt sind)."""
    if not interactive:
        return {}
    current = {}
    try:
        current = json.loads(out(["runuser", "-u", "www-data", "--", "php", str(ROOT / "addons/lib/photobooth-config.php"), str(ROOT), "ftp", "login"]))
    except ValueError:
        pass
    s = {}
    u = prof.get("upload", {})
    if u.get("aktiv") and not current.get("ftp", {}).get("password"):
        pw = getpass.getpass("FTP-Passwort für %s@%s: " % (u.get("benutzer", ""), u.get("server", "")))
        if pw:
            s["ftp[password]"] = pw
    if current.get("login", {}).get("enabled") and not current.get("login", {}).get("password"):
        pw = getpass.getpass("Neues Passwort für das Photobooth-Adminpanel: ")
        if pw:
            s["login[password]"] = pw
    return s


# ---------------------------------------------------------------------------------------------
# Befehle
# ---------------------------------------------------------------------------------------------
def cmd_install(a):
    require_root()
    check_os()
    prof = load_profile(a.profil)
    install_packages()
    setup_users(prof)
    install_photobooth(prof)
    restore_profile_files(prof, overwrite_config=a.config_ueberschreiben)
    setup_printer(prof)
    setup_kiosk(prof)
    install_addons(prof, a.token_datei)
    apply_settings(prof, ask_secrets(prof, sys.stdin.isatty()))
    camera_settings(prof)
    say("Fertig. Neustart empfohlen (automatische Anmeldung + Kiosk): sudo reboot")


def cmd_apply(a):
    require_root()
    prof = load_profile(a.profil)
    restore_profile_files(prof, overwrite_config=False)
    setup_printer(prof)
    apply_settings(prof)
    camera_settings(prof)
    say("Angewendet. Die Startseite lädt von selbst neu, sobald die Box ruht.")


def cmd_plan(a):
    prof = load_profile(a.profil)
    for k, v in sorted(photobooth_changes(prof).items()):
        print("%-32s = %r" % (k, v))


def cmd_snapshot(a):
    require_root()
    dst = Path(a.ziel)
    dst.mkdir(parents=True, exist_ok=True)
    say("Snapshot nach %s" % dst)
    r = run(["php", str(HERE / "config-export.php"), str(ROOT)], quiet=True)
    (dst / "photobooth-config.php").write_text(r.stdout)
    print("   photobooth-config.php (ohne Passwörter)")
    files = dst / "dateien"
    if files.exists():
        shutil.rmtree(files)
    for rel in ["private"] + untracked_files():
        src = ROOT / rel
        if src.is_dir():
            shutil.copytree(src, files / rel, dirs_exist_ok=True)
        elif src.is_file():
            (files / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, files / rel)
        print("   dateien/%s" % rel)
    pdir = dst / "drucker"
    pdir.mkdir(exist_ok=True)
    for ppd in Path("/etc/cups/ppd").glob("*.ppd"):
        shutil.copy2(ppd, pdir / ppd.name)
        print("   drucker/%s" % ppd.name)
    (pdir / "geraete.txt").write_text(out(["lpstat", "-v"]))
    owner = os.environ.get("SUDO_USER")
    if owner:  # damit der aufrufende Benutzer den Snapshot abholen und löschen kann
        run(["chown", "-R", owner, str(dst)], check=False)
    say("Fertig. fotobox.toml selbst wird nicht verändert.")


def untracked_files():
    """Eigene Dateien im Photobooth-Ordner, die nicht aus dem Repo kommen (z. B. Logo)."""
    r = out(["git", "-c", "safe.directory=%s" % ROOT, "-C", str(ROOT), "ls-files", "--others", "--exclude-standard"])
    return [l for l in r.splitlines() if l and not re.match(r"(data|private|api/.*\.jpe?g$|HEAD$)", l)]


def cmd_kamera_messen(a):
    require_root()
    say("Auslösezeit messen: Die Kamera löst %d-mal aus (Bilder nur in /tmp)" % a.anzahl)
    if run(["systemctl", "is-active", "--quiet", "go2rtc"], check=False).returncode == 0:
        print("   go2rtc läuft – ohne Zuschauer gibt es die Kamera frei")
    times = []
    for i in range(a.anzahl):
        with tempfile.TemporaryDirectory() as t:
            log = Path(t) / "gp.log"
            start = time.monotonic()
            run(["gphoto2", "--set-config", "output=Off", "--capture-image-and-download", "--filename", t + "/x.jpg",
                 "--debug", "--debug-logfile=" + str(log)], check=False, quiet=True)
            total = time.monotonic() - start
            rel = next((float(l.split()[0]) for l in log.read_text(errors="replace").splitlines()
                        if "Sending PTP_OC 0x910f" in l or "Sending PTP_OC 0x100e" in l), None) if log.exists() else None
        print("   Foto %d: Auslösebefehl nach %s s, fertig nach %.2f s" % (i + 1, "%.2f" % rel if rel else "?", total))
        if rel:
            times.append(rel)
        time.sleep(2)
    if not times:
        die("Keine Auslösezeit gefunden (Kamera angeschlossen? gphoto2 --auto-detect)")
    base = sum(times) / len(times)
    print()
    print("   Auslösebefehl im Schnitt nach %.0f ms. Dazu kommen ~150 ms Photobooth/Skript und der Fokus:" % (base * 1000))
    print("     manueller Fokus  → ausloese_vorlauf_ms ≈ %d" % round((base + 0.15 + 0.1) * 1000, -2))
    print("     Autofokus        → ausloese_vorlauf_ms ≈ %d (schwankt mit dem Licht)" % round((base + 0.15 + 0.4) * 1000, -2))
    print("   Danach nach Gehör feinstellen: Klick nach der „0“ → erhöhen, davor → verringern.")


def main(argv=None):
    p = argparse.ArgumentParser(description="Fotobox einrichten, anpassen und sichern")
    sub = p.add_subparsers(dest="befehl", required=True)
    s = sub.add_parser("install", help="frisches Ubuntu 24.04 komplett einrichten")
    s.add_argument("profil")
    s.add_argument("--token-datei", help="Box-Token für die Fernsteuerung (wird nach dem Einlesen gelöscht)")
    s.add_argument("--config-ueberschreiben", action="store_true", help="vorhandene Photobooth-Konfiguration durch den Snapshot ersetzen")
    s.set_defaults(func=cmd_install)
    s = sub.add_parser("apply", help="Profil auf die laufende Box anwenden")
    s.add_argument("profil")
    s.set_defaults(func=cmd_apply)
    s = sub.add_parser("plan", help="nur anzeigen, welche Einstellungen das Profil setzt")
    s.add_argument("profil")
    s.set_defaults(func=cmd_plan)
    s = sub.add_parser("snapshot", help="Stand der Box (ohne Passwörter) sichern")
    s.add_argument("ziel")
    s.set_defaults(func=cmd_snapshot)
    s = sub.add_parser("kamera-messen", help="Auslösezeit der Kamera messen")
    s.add_argument("--anzahl", type=int, default=3)
    s.set_defaults(func=cmd_kamera_messen)
    a = p.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
