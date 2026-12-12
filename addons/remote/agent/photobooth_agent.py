#!/usr/bin/env python3
"""Photobooth-Fernsteuerung — Agent auf der Fotobox.

Fragt regelmäßig beim Heimserver nach (über das VPN), meldet den Zustand der Box und führt
fest definierte Aufträge aus. Es gibt KEINE beliebigen Befehle, nur diese Auftragsarten:

  config     Einstellungen ändern (über die Speicherlogik des Photobooth-Adminpanels)
  new-event  Neue Feier starten: Upload-Warteschlange abwarten, Fotos ins Archiv auf der Box
             verschieben, Photobooth-Reset (ohne Config), Titel/Ordner/QR setzen, Test-Upload

Wohin und wie oft gefragt wird, steht in Photobooth selbst (Adminpanel → Fernsteuerung,
remotecontrol.*); nur das Zugangs-Token liegt in einer eigenen Datei. Änderungen laufen erst, wenn
die Box ruht (remotecontrol.idle_seconds), außer der Auftrag ist als „sofort" markiert. Archive älter
als remotecontrol.archive_keep_days werden gelöscht. Der Uploader liest Photobooth-Änderungen selbst.
Python >= 3.9, nur Standardbibliothek. Läuft als www-data (systemd) – kein root nötig.
"""
import argparse
import datetime as dt
import hashlib
import http.client
import json
import logging
import os
import pwd
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "1.1.0"
DEFAULT_CONFIG = "/etc/photobooth-agent/config.json"
LOG = logging.getLogger("photobooth-agent")

DEFAULTS = {
    "token_file": "/etc/photobooth-agent/token",
    "photobooth_root": "/var/www/html",
    "php_dir": "/opt/photobooth-addons/remote/agent/php",
    "config_helper": "/opt/photobooth-addons/lib/photobooth-config.php",
    "web_user": "www-data",
    "state_dir": "/var/lib/photobooth-agent",
    "archive_dir": "/srv/fotobox-archiv",
    "archive_owner": "",
    "archive_keep_days": 365,
    "poll_seconds": 30,
    "busy_poll_seconds": 10,
    "idle_seconds": 60,
    "network_timeout": 20,
    "gallery_base_url": "",  # leer = Photobooth-Einstellung ftp[website]
    "uploader": "/usr/local/bin/photobooth-upload",
    "printer": "",
    "known_photobooth_versions": ["4.99.0"],
    "max_attempts": 3,
}
MEDIA_DIRS = ("images", "thumbs", "print", "keying", "qrcodes", "test", "tmp")
ACTIVITY_DIRS = ("images", "thumbs", "tmp", "print")
PHOTO_RE = re.compile(r".+\.(jpe?g|png|gif|mp4)$", re.I)
FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def slug(text):
    """Wie Photobooths SlugUtility (für Archivnamen; die QR-Adresse rechnet PHP selbst)."""
    text = re.sub(r"[^\w\d]+", "-", text, flags=re.U)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^-\w]+", "", text).strip("-")
    text = re.sub(r"-+", "-", text).lower()
    return text or "n-a"


def load_config(path):
    """Optionale lokale Datei für Pfade/Sonderfälle; Server-Adresse & Co. kommen aus Photobooth."""
    cfg = dict(DEFAULTS)
    try:
        with open(path, encoding="utf-8") as stream:
            cfg.update(json.load(stream))
    except FileNotFoundError:
        pass
    return cfg


def printer_from_command(command):
    m = re.search(r"(?:^|\s)-[dP]\s*(\S+)", command or "")
    return m.group(1) if m else ""


class Runner:
    """Führt die wenigen erlaubten Programme aus. In Tests ersetzbar."""

    def __init__(self, cfg):
        self.cfg = cfg

    def _as_web(self):
        if os.geteuid() != 0:
            return []
        return ["runuser", "-u", self.cfg["web_user"], "--"]

    def php(self, script, stdin=None, timeout=120):
        cmd = self._as_web() + ["php", str(Path(self.cfg["php_dir"]) / script), self.cfg["photobooth_root"]]
        r = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout, cwd="/")
        try:
            data = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else None
        except (ValueError, IndexError):
            data = None
        if script == "export.php":
            if r.returncode or data is None:
                raise RuntimeError("Export fehlgeschlagen: " + (r.stderr.strip() or r.stdout.strip())[:400])
            return data
        if data is None:
            raise RuntimeError(script + " ohne Antwort: " + (r.stderr.strip() or r.stdout.strip())[:400])
        return data

    def pbconfig(self, *sections):
        """Photobooth-Konfiguration (mit Standardwerten) über addons/lib/photobooth-config.php."""
        cmd = self._as_web() + ["php", self.cfg["config_helper"], self.cfg["photobooth_root"], *sections]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, cwd="/")
        if r.returncode:
            raise RuntimeError("Photobooth-Konfiguration nicht lesbar: " + r.stderr.strip()[:300])
        return json.loads(r.stdout)

    def uploader(self, *args, as_web=True, timeout=120):
        cmd = (self._as_web() if as_web else []) + [self.cfg["uploader"], *args]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd="/")

    def text(self, *cmd, timeout=10):
        try:
            return subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout).stdout
        except (OSError, subprocess.SubprocessError):
            return ""

    def http_json(self, url):
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def http_ok(self, url):
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                return resp.status == 200
        except (urllib.error.URLError, OSError):
            return False


class Box:
    def __init__(self, cfg, runner=None):
        self.cfg = cfg
        self.run = runner or Runner(cfg)
        self.root = Path(cfg["photobooth_root"])
        self.data = self.root / "data"
        self.state = Path(cfg["state_dir"])
        self.archive = Path(cfg["archive_dir"])
        self._export = None
        self._export_key = None

    # ---------- Zustand ----------
    def config_file(self):
        return self.root / "config" / "my.config.inc.php"

    def config_hash(self):
        try:
            return hashlib.sha256(self.config_file().read_bytes()).hexdigest()[:16]
        except FileNotFoundError:
            return "none"

    def export(self, force=False):
        """Einstellungsbeschreibung + Werte (Passwörter maskiert). Zwischengespeichert, bis sich die Config ändert."""
        key = (self.config_hash(), self._mtime(self.root / "package.json"), self._mtime(self.root / "lib" / "configsetup.inc.php"))
        if force or self._export is None or key != self._export_key:
            self._export = self.run.php("export.php")
            self._export_key = key
        return self._export

    @staticmethod
    def _mtime(p):
        try:
            return p.stat().st_mtime_ns
        except FileNotFoundError:
            return 0

    def remote_settings(self):
        """remotecontrol.* aus Photobooth (zwischengespeichert, bis sich die Config ändert)."""
        key = self.config_hash()
        if getattr(self, "_rc_key", None) != key:
            data = self.run.pbconfig("remotecontrol", "commands")
            rc = dict(data.get("remotecontrol") or {})
            rc["printer"] = printer_from_command((data.get("commands") or {}).get("print", ""))
            self._rc, self._rc_key = rc, key
        return self._rc

    def printer(self):
        if self.cfg.get("printer"):
            return self.cfg["printer"]
        try:
            name = self.remote_settings().get("printer")
        except Exception:
            name = ""
        if not name:
            out = self.run.text("lpstat", "-d")
            name = out.split(":", 1)[1].strip() if ":" in out else ""
        return name

    def schema_hash(self, exp):
        raw = json.dumps(exp.get("sections", []), sort_keys=True, ensure_ascii=False).encode()
        return hashlib.sha256(raw).hexdigest()[:16]

    def last_activity(self):
        newest = 0.0
        for name in ACTIVITY_DIRS:
            d = self.data / name
            if not d.is_dir():
                continue
            with os.scandir(d) as it:
                for e in it:
                    try:
                        newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                    except FileNotFoundError:
                        pass
        return newest

    def print_jobs(self):
        printer = self.printer()
        if not printer:
            return 0
        out = self.run.text("lpstat", "-o", printer)
        return len([line for line in out.splitlines() if line.strip()])

    def capture_running(self):
        return bool(self.run.text("pgrep", "-x", "gphoto2").strip())

    def idle_for(self):
        """Sekunden seit der letzten Aktivität; 0 = gerade beschäftigt."""
        if self.print_jobs() or self.capture_running():
            return 0
        last = self.last_activity()
        return max(0, int(time.time() - last)) if last else 10 ** 9

    def photos(self):
        d = self.data / "images"
        if not d.is_dir():
            return 0, None
        n, newest = 0, 0.0
        with os.scandir(d) as it:
            for e in it:
                if e.is_file() and PHOTO_RE.match(e.name):
                    n += 1
                    newest = max(newest, e.stat().st_mtime)
        return n, (dt.datetime.fromtimestamp(newest).astimezone().isoformat(timespec="seconds") if newest else None)

    def upload_status(self):
        r = self.run.uploader("status", "--json")
        if r.returncode:
            return {"ok": False, "error": (r.stderr.strip() or r.stdout.strip())[-300:]}
        try:
            s = json.loads(r.stdout)
        except ValueError:
            return {"ok": False, "error": "Status nicht lesbar"}
        failing = [j for j in s.get("jobs", []) if j.get("attempts")]
        return {"ok": True, "pending": int(s.get("pending", 0)), "done": int(s.get("done", 0)),
                "pending_bytes": int(s.get("pending_bytes", 0)), "retrying": len(failing),
                "last_error": (failing[0].get("error") or "")[:200] if failing else ""}

    def archives(self):
        out = []
        if not self.archive.is_dir():
            return out
        for d in sorted(self.archive.iterdir(), reverse=True):
            if not d.is_dir():
                continue
            info = self._archive_info(d)
            out.append({"name": d.name, "photos": info.get("photos"), "created": info.get("created"),
                        "title": info.get("title"), "bytes": info.get("bytes")})
        return out[:50]

    @staticmethod
    def _archive_info(d):
        try:
            return json.loads((d / "info.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"created": dt.datetime.fromtimestamp(d.stat().st_mtime).astimezone().isoformat(timespec="seconds")}

    def status(self):
        n, last = self.photos()
        du = shutil.disk_usage(str(self.root))
        lsusb = self.run.text("lsusb")
        name = self.printer()
        printer = self.run.text("lpstat", "-p", name).strip().splitlines() if name else ["kein Drucker eingerichtet"]
        try:
            uptime = int(float(Path("/proc/uptime").read_text().split()[0]))
        except (OSError, ValueError):
            uptime = None
        return {
            "photos": n, "last_photo": last, "idle_seconds": min(self.idle_for(), 10 ** 7),
            "upload": self.upload_status(),
            "disk_free": du.free, "disk_total": du.total,
            "camera": "04a9:" in lsusb, "camera_name": next((l.split(" ", 6)[-1] for l in lsusb.splitlines() if "04a9:" in l), ""),
            "printer": printer[0] if printer else "", "print_jobs": self.print_jobs(),
            # Photobooth selbst (api/printerStatus.php): USB-Drucker wirklich angeschlossen? None = unbekannt
            "printer_connected": (self.run.http_json("http://127.0.0.1/api/printerStatus.php") or {}).get("connected"),
            "uptime": uptime, "archives": self.archives(),
        }

    # ---------- Änderungen ----------
    def backup_config(self):
        d = self.state / "config-backups"
        d.mkdir(parents=True, exist_ok=True)
        src = self.config_file()
        if not src.exists():
            return None
        dst = d / ("my.config.inc.php." + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(src, dst)
        os.chmod(dst, 0o600)
        for old in sorted(d.glob("my.config.inc.php.*"))[:-30]:
            old.unlink()
        return dst

    def restore_config(self, backup):
        dst = self.config_file()
        st = dst.stat() if dst.exists() else None
        shutil.copy2(backup, dst)
        if st and os.geteuid() == 0:
            os.chown(dst, st.st_uid, st.st_gid)

    def apply(self, changes, derive_qr=False):
        payload = {"changes": changes}
        if derive_qr:
            payload["derive_qr"] = self.cfg["gallery_base_url"] or True
        res = self.run.php("apply.php", stdin=json.dumps(payload))
        if res.get("status") != "success":
            raise RuntimeError(res.get("message", "Speichern fehlgeschlagen"))
        self._export = None
        return res

    def frontend_ok(self):
        return self.run.http_ok("http://127.0.0.1/")

    def upload_check(self):
        r = self.run.uploader("check", timeout=180)
        text = (r.stdout.strip() + "\n" + r.stderr.strip()).strip()
        return r.returncode == 0, text[-500:]

    def archive_event(self, title, log):
        """Verschiebt alle Medien der laufenden Feier in einen Archivordner auf der Box (kein Kopieren übers Netz)."""
        n, last = self.photos()
        if not any(p.is_file() for name in MEDIA_DIRS if (self.data / name).is_dir() for p in (self.data / name).iterdir()):
            log("Keine Fotos auf der Box — nichts zu archivieren")
            return None, 0
        day = (last or dt.datetime.now().astimezone().isoformat())[:10]
        base = day + "_" + slug(title or "ohne-titel")
        target = self.archive / base
        i = 2
        while target.exists():
            target = self.archive / ("%s-%d" % (base, i))
            i += 1
        target.mkdir(parents=True)
        moved = 0
        total = 0
        for name in MEDIA_DIRS:
            src = self.data / name
            if not src.is_dir():
                continue
            files = [p for p in src.iterdir() if p.is_file()]
            if not files:
                continue
            (target / name).mkdir()
            for p in files:
                total += p.stat().st_size
                shutil.move(str(p), str(target / name / p.name))
                if name == "images" and PHOTO_RE.match(p.name):
                    moved += 1
        for extra in list(self.data.glob("*.txt")) + list(self.data.glob("*.csv")) + [self.config_file()]:
            if extra.is_file():
                shutil.copy2(extra, target / extra.name)
        info = {"title": title, "photos": moved, "bytes": total,
                "created": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "agent": VERSION}
        (target / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        self._chown_tree(target)
        log("%d Fotos (%.0f MB) nach %s verschoben" % (moved, total / 1e6, target))
        return target.name, moved

    def _chown_tree(self, top):
        if os.geteuid() != 0 or not self.cfg.get("archive_owner"):
            # als www-data: Gruppe www-data darf lesen (z. B. Benutzer photobooth)
            for dirpath, dirnames, filenames in os.walk(top):
                os.chmod(dirpath, 0o750)
                for f in filenames:
                    os.chmod(os.path.join(dirpath, f), 0o640)
            return
        try:
            acc = pwd.getpwnam(self.cfg["archive_owner"])
        except KeyError:
            return
        for dirpath, dirnames, filenames in os.walk(top):
            os.chown(dirpath, acc.pw_uid, acc.pw_gid)
            os.chmod(dirpath, 0o750)
            for f in filenames:
                p = os.path.join(dirpath, f)
                os.chown(p, acc.pw_uid, acc.pw_gid)
                os.chmod(p, 0o640)

    def prune_archives(self, now=None):
        """Archive älter als archive_keep_days löschen. Gibt die Namen der gelöschten zurück."""
        if not self.archive.is_dir():
            return []
        limit = (now or time.time()) - int(self.cfg["archive_keep_days"]) * 86400
        removed = []
        for d in self.archive.iterdir():
            if not d.is_dir() or d.is_symlink():
                continue
            info = self._archive_info(d)
            try:
                created = dt.datetime.fromisoformat(info["created"]).timestamp()
            except (KeyError, ValueError, TypeError):
                created = d.stat().st_mtime
            if created < limit:
                shutil.rmtree(d)
                removed.append(d.name)
        return removed


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    """Verbindet zu einer festen IP, prüft das Zertifikat aber weiter auf den Hostnamen der URL.
    Für Netze, deren DNS den (internen) Servernamen nicht kennt – z. B. Mobilfunk-Router mit VPN."""

    def __init__(self, ip, context):
        super().__init__(context=context)
        self.ip = ip
        self.ctx = context

    def https_open(self, req):
        ip, ctx = self.ip, self.ctx

        class Connection(http.client.HTTPSConnection):
            def connect(self):
                sock = socket.create_connection((ip, self.port or 443), self.timeout)
                self.sock = ctx.wrap_socket(sock, server_hostname=self.host)

        return self.do_open(Connection, req)


class Api:
    def __init__(self, cfg):
        self.cfg = cfg
        self.base = ""
        self.ip = None
        self.opener = None
        self.token = ""
        self.timeout = float(cfg["network_timeout"])

    def configure(self, url, ip=""):
        url = (url or "").rstrip("/")
        if not url.startswith("https://") and not self.cfg.get("allow_http"):
            raise ValueError("Server-Adresse muss mit https:// beginnen")
        token = Path(self.cfg["token_file"]).read_text(encoding="utf-8").strip()
        if len(token) < 32:
            raise ValueError("Token in %s fehlt oder ist zu kurz" % self.cfg["token_file"])
        if (url, ip or None, token) == (self.base, self.ip, self.token) and self.opener:
            return
        ctx = ssl.create_default_context()
        handlers = [_PinnedHTTPSHandler(ip, ctx)] if ip else [urllib.request.HTTPSHandler(context=ctx)]
        # Keine Proxy-Umgebungsvariablen übernehmen: Ziel ist immer direkt der Heimserver.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), *handlers)
        self.base, self.ip, self.token = url, ip or None, token
        LOG.info("Fernsteuerungs-Server: %s%s", url, " über %s" % ip if ip else "")

    def post(self, path, body):
        if not self.opener:
            raise RuntimeError("Server nicht konfiguriert")
        data = json.dumps(body, ensure_ascii=False).encode()
        req = urllib.request.Request(self.base + path, data=data, method="POST", headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + self.token,
            "User-Agent": "photobooth-agent/" + VERSION})
        with self.opener.open(req, timeout=self.timeout) as resp:
            raw = resp.read()
        return json.loads(raw) if raw else {}


class Agent:
    def __init__(self, cfg, api, box):
        self.cfg, self.api, self.box = cfg, api, box
        self.stop = False
        self.last_prune = 0.0
        self.disabled_logged = False

    # ---------- Rückmeldungen ----------
    def report(self, job, state, message="", log=None, result=None, progress=None, attempt=False):
        body = {"state": state, "message": message}
        if attempt:
            body["attempt"] = True
        if log:
            body["log"] = log
        if result is not None:
            body["result"] = result
        if progress is not None:
            body["progress"] = progress
        try:
            self.api.post("/api/box/jobs/" + job["id"], body)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            LOG.warning("Rückmeldung zu Auftrag %s fehlgeschlagen: %s", job["id"], exc)

    # ---------- eine Runde ----------
    def tick(self):
        rc = self.box.remote_settings()
        if not rc.get("enabled") or not rc.get("server_url"):
            if not self.disabled_logged:
                LOG.info("Fernsteuerung ist in Photobooth ausgeschaltet oder ohne Server-Adresse (Adminpanel → Fernsteuerung)")
                self.disabled_logged = True
            return False, 60
        self.disabled_logged = False
        self.api.configure(rc["server_url"], rc.get("server_ip") or "")
        for key in ("idle_seconds", "archive_keep_days", "poll_seconds"):
            if rc.get(key) is not None:
                self.cfg[key] = int(rc[key])
        exp = self.box.export()
        version = exp.get("photobooth_version", "")
        status = self.box.status()
        values = exp.get("values", {})
        status["event"] = {"title": values.get("ftp[title]"), "folder": values.get("ftp[folder]"), "qr_url": values.get("qr[url]")}
        body = {"agent_version": VERSION, "photobooth_version": version, "config_hash": self.box.config_hash(),
                "schema_hash": self.box.schema_hash(exp), "status": status}
        resp = self.api.post("/api/box/poll", body)
        if resp.get("need_export"):
            self.api.post("/api/box/export", {"photobooth_version": version, "config_hash": body["config_hash"],
                                               "schema_hash": body["schema_hash"], "sections": exp.get("sections", []),
                                               "values": values})
        if time.time() - self.last_prune > 6 * 3600:
            self.last_prune = time.time()
            removed = self.box.prune_archives()
            if removed:
                LOG.info("Alte Archive gelöscht: %s", ", ".join(removed))
        busy = False
        for job in resp.get("jobs", []):
            busy = True
            self.handle(job, version)
            break  # immer nur ein Auftrag je Runde
        return busy, int(self.cfg["poll_seconds"])

    def handle(self, job, version):
        kind = job.get("type")
        if int(job.get("attempts", 0)) >= int(self.cfg["max_attempts"]):
            return self.report(job, "failed", "Abgebrochen: %d Versuche ohne Abschluss" % job["attempts"])
        if version not in self.cfg["known_photobooth_versions"]:
            return self.report(job, "failed", "Photobooth %s ist dem Agenten unbekannt — aus Vorsicht nichts geändert. "
                                              "Nach Prüfung in known_photobooth_versions eintragen." % version)
        try:
            if kind == "config":
                return self.job_config(job)
            if kind == "new-event":
                return self.job_new_event(job)
            return self.report(job, "failed", "Unbekannte Auftragsart: %s" % kind)
        except Exception as exc:  # Auftrag scheitert, Agent läuft weiter
            LOG.exception("Auftrag %s gescheitert", job.get("id"))
            return self.report(job, "failed", str(exc)[:500])

    def wait_idle(self, job):
        if job.get("apply_now"):
            return True
        idle = self.box.idle_for()
        need = int(self.cfg["idle_seconds"])
        if idle >= need:
            return True
        self.report(job, "waiting", "Wartet, bis die Box %d s ruht (gerade aktiv)" % need if idle == 0 else
                    "Wartet, bis die Box %d s ruht (ruht seit %d s)" % (need, idle))
        return False

    def job_config(self, job):
        changes = job.get("payload", {}).get("changes") or {}
        if not isinstance(changes, dict) or not changes:
            return self.report(job, "failed", "Keine Änderungen im Auftrag")
        if not self.wait_idle(job):
            return
        log = []
        say = lambda m: (log.append(m), LOG.info("%s: %s", job["id"], m))
        self.report(job, "running", "Wird übernommen …", attempt=True)
        backup = self.box.backup_config()
        say("Config gesichert" + (": " + backup.name if backup else " (keine vorhanden)"))
        res = self.box.apply(changes, derive_qr=bool(job.get("payload", {}).get("derive_qr")))
        say("Gespeichert: " + ", ".join(res.get("applied", [])))
        if res.get("qr_url"):
            say("QR-Code zeigt jetzt auf " + res["qr_url"])
        if not self.box.frontend_ok():
            if backup:
                self.box.restore_config(backup)
            return self.report(job, "failed", "Photobooth-Startseite antwortet nach dem Speichern nicht — alte Config wiederhergestellt", log)
        warnings = self.verify(changes)
        upload_ok = True
        if any(k.startswith("ftp[") for k in changes):
            # Der Uploader liest Photobooth-Änderungen selbst – hier nur den Weg prüfen.
            upload_ok, text = self.box.upload_check()
            say("Upload-Test " + ("erfolgreich" if upload_ok else "FEHLGESCHLAGEN") + (": " + text if text else ""))
        self.box.export(force=True)
        msg = "Übernommen" + (" — mit Hinweisen" if warnings or not upload_ok else "")
        self.report(job, "done", msg, log + warnings, result={"warnings": warnings, "upload_ok": upload_ok})

    def verify(self, changes):
        """Hat Photobooth Werte beim Speichern selbst korrigiert (z. B. Rahmen ohne Datei)? Dann melden."""
        values = self.box.export(force=True).get("values", {})
        out = []
        for name, want in changes.items():
            have = values.get(name)
            if isinstance(have, dict) and have.get("secret"):
                continue
            if str(have).lower() != str(want).lower() and not (isinstance(want, list) and have == want):
                out.append("Hinweis: %s ist jetzt %r statt %r (von Photobooth beim Speichern angepasst)" % (name, have, want))
        return out

    def job_new_event(self, job):
        p = job.get("payload", {})
        title = str(p.get("title", "")).strip()
        folder = str(p.get("folder", "")).strip()
        extra = p.get("changes") or {}
        if not title or not FOLDER_RE.match(folder):
            return self.report(job, "failed", "Titel fehlt oder Ordnername ungültig (nur Buchstaben, Ziffern, . _ -)")
        up = self.box.upload_status()
        if not up.get("ok"):
            return self.report(job, "waiting", "Upload-Status nicht lesbar: " + up.get("error", ""))
        if up["pending"]:
            msg = "Wartet auf den Upload: noch %d Foto%s" % (up["pending"], "" if up["pending"] == 1 else "s")
            if up.get("retrying"):
                msg += " — %d mit Fehlversuchen (%s)" % (up["retrying"], up.get("last_error", ""))
            return self.report(job, "waiting", msg, progress={"pending": up["pending"]})
        if not self.wait_idle(job):
            return
        log = []
        say = lambda m: (log.append(m), LOG.info("%s: %s", job["id"], m))
        self.report(job, "running", "Neue Feier wird eingerichtet …", attempt=True)
        old = self.box.export().get("values", {})
        old_title = str(old.get("ftp[title]") or "")
        backup = self.box.backup_config()
        say("Config gesichert" + (": " + backup.name if backup else ""))
        name, moved = self.box.archive_event(old_title, say)
        res = self.box.run.php("reset.php")
        if res.get("status") != "success":
            raise RuntimeError(res.get("message", "Reset fehlgeschlagen"))
        say("Photobooth zurückgesetzt (Bilder-, Druck- und Mail-Datenbank; Config bleibt)")
        changes = dict(extra)
        changes.update({"ftp[title]": title, "ftp[folder]": folder})
        res = self.box.apply(changes, derive_qr=True)
        say("Neue Feier eingetragen, QR-Code zeigt auf " + str(res.get("qr_url")))
        if not self.box.frontend_ok():
            if backup:
                self.box.restore_config(backup)
            return self.report(job, "failed", "Photobooth-Startseite antwortet nicht — alte Config wiederhergestellt. "
                                              "Die Fotos liegen im Archiv " + (name or "(keine)"), log)
        warnings = self.verify(changes)
        ok, text = self.box.upload_check()
        say("Upload-Test " + ("erfolgreich" if ok else "FEHLGESCHLAGEN") + (": " + text if text else ""))
        self.box.export(force=True)
        msg = ("Bereit für „%s“" % title) if ok and not warnings else ("Eingerichtet für „%s“ — bitte Hinweise prüfen" % title)
        self.report(job, "done", msg, log + warnings,
                    result={"qr_url": res.get("qr_url"), "archive": name, "archived_photos": moved, "upload_ok": ok, "warnings": warnings})

    def loop(self):
        backoff = 5
        while not self.stop:
            try:
                busy, poll = self.tick()
                backoff = 5
                wait = int(self.cfg["busy_poll_seconds"]) if busy else poll
            except (urllib.error.URLError, OSError) as exc:
                LOG.warning("Server nicht erreichbar: %s", exc)
                wait = backoff
                backoff = min(300, backoff * 2)
            except Exception:
                LOG.exception("Fehler in der Runde")
                wait = 60
            end = time.time() + max(2, wait)
            while not self.stop and time.time() < end:
                time.sleep(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Photobooth-Fernsteuerung: Agent")
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="Dauerbetrieb (systemd)")
    sub.add_parser("once", help="eine Runde: Status melden, höchstens einen Auftrag bearbeiten")
    sub.add_parser("status", help="Zustand der Box lokal anzeigen (ohne Server)")
    sub.add_parser("prune", help="alte Archive jetzt löschen")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)
    cfg = load_config(args.config)
    box = Box(cfg)
    if args.command == "status":
        print(json.dumps(box.status(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "prune":
        print("Gelöscht: " + (", ".join(box.prune_archives()) or "nichts"))
        return 0
    agent = Agent(cfg, Api(cfg), box)
    if args.command == "once":
        agent.tick()
        return 0

    def stop(signum, frame):
        agent.stop = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    LOG.info("photobooth-agent %s gestartet", VERSION)
    agent.loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
