#!/usr/bin/env python3
"""Durable, local post-photo queue for PhotoboothProject. Python >= 3.9, Linux."""
import argparse
import base64
import contextlib
import fcntl
import ftplib
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import shutil
import signal
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import uuid

DEFAULT_CONFIG = "/etc/photobooth-upload/config.json"
LOG = logging.getLogger("photobooth-upload")
NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,230}\.(?:jpg|jpeg|png)", re.I)
GALLERY_FILES = ("config.inc.php", "index.php")


def clean_path(value):
    if not isinstance(value, str) or not value or any(c in value for c in "\r\n\0\\"):
        raise ValueError("Ungueltiger Remote-Pfad")
    if ".." in PurePosixPath(value).parts:
        raise ValueError("Remote-Pfade duerfen kein '..' enthalten")
    return str(PurePosixPath(value))


def validate_config(cfg, need_remote=True):
    if cfg.get("version") != 1:
        raise ValueError("config.json: version muss 1 sein")
    for key in ("state_dir", "images_dir", "thumbs_dir"):
        if not Path(cfg[key]).is_absolute():
            raise ValueError(key + " muss ein absoluter Pfad sein")
    if not 1 <= float(cfg.get("network_timeout", 20)) <= 300:
        raise ValueError("network_timeout muss zwischen 1 und 300 Sekunden liegen")
    if not 0.1 <= float(cfg.get("poll_seconds", 1)) <= 60:
        raise ValueError("poll_seconds muss zwischen 0.1 und 60 liegen")
    if not need_remote:
        return cfg
    remote = cfg["remote"]
    if remote["protocol"] not in ("ftp", "ftps", "sftp"):
        raise ValueError("Unterstuetzt werden ftp, ftps (explizites TLS), sftp")
    for key in ("host", "username"):
        if not remote.get(key) or any(c in remote[key] for c in "\r\n\0"):
            raise ValueError("Ungueltiger Remote-Wert: " + key)
    if "://" in remote["host"]:
        raise ValueError("host muss ein Hostname ohne ftp:// oder sftp:// sein")
    if not 0 < int(remote.get("port", 22 if remote["protocol"] == "sftp" else 21)) < 65536:
        raise ValueError("Ungueltiger Port")
    if any(c in remote.get("password", "") for c in "\r\n\0"):
        raise ValueError("Passwort enthaelt ein nicht unterstuetztes Steuerzeichen")
    cfg["remote_dir"] = clean_path(cfg["remote_dir"])
    gallery = cfg.get("gallery", {})
    if gallery.get("enabled", False) and not Path(gallery.get("directory", "")).is_absolute():
        raise ValueError("Galeriedateien fehlen: zuerst 'prepare-gallery PHOTOBOOTH_PFAD' ausfuehren")
    return cfg


def load_config(path):
    with open(path, encoding="utf-8") as stream:
        return validate_config(json.load(stream))


def read_photobooth(root, timeout=15):
    """Upload-Ziel und Galerie live aus der Photobooth-Konfiguration lesen (kein Import-Schritt noetig)."""
    helper = Path(__file__).with_name("import-photobooth.php")
    result = subprocess.run(["php", str(helper), root, "--live"], capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        # Der Helfer gibt nur kontrollierte Meldungen aus, nie Zugangsdaten.
        raise RuntimeError(result.stderr.strip() or "Photobooth-Konfiguration konnte nicht gelesen werden")
    return json.loads(result.stdout)


class Settings:
    """config.json plus -- bei "source": "photobooth" -- die aktuellen Photobooth-Einstellungen.

    Aenderungen im Adminpanel (Ordner, Titel, Zugang, Schalter) wirken ohne Import und ohne Neustart:
    Bei jeder Abfrage wird nur der Zeitstempel von my.config.inc.php verglichen; erst wenn er sich aendert,
    wird die Photobooth-Konfiguration neu gelesen. Bereits eingereihte Fotos behalten ihr altes Ziel.
    """

    def __init__(self, path, reader=read_photobooth):
        self.path = Path(path)
        self.reader = reader
        self.cfg = None
        self.enabled = True
        self.stamp = None
        self.error = ""

    def _stamp(self, base):
        files = [self.path]
        if base.get("source") == "photobooth":
            files.append(Path(base["photobooth_root"]) / "config" / "my.config.inc.php")
        stamp = []
        for path in files:
            try:
                st = path.stat()
                stamp.append((st.st_ino, st.st_size, st.st_mtime_ns))
            except FileNotFoundError:
                stamp.append(None)
        return tuple(stamp)

    def current(self):
        with self.path.open(encoding="utf-8") as stream:
            base = json.load(stream)
        stamp = self._stamp(base)
        if self.cfg is not None and stamp == self.stamp:
            return self.cfg
        self.stamp = stamp
        if base.get("source") != "photobooth":
            self.cfg, self.enabled, self.error = validate_config(base), True, ""
            return self.cfg
        root = str(base["photobooth_root"])
        try:
            data = self.reader(root)
            cfg = dict(base)
            cfg.setdefault("images_dir", root + "/data/images")
            cfg.setdefault("thumbs_dir", root + "/data/thumbs")
            remote = dict(base.get("remote", {}))
            remote.update(data.get("remote", {}))
            cfg["remote"] = remote
            cfg["remote_dir"] = data.get("remote_dir", "/")
            cfg["suggested_qr_url"] = data.get("suggested_qr_url", "")
            enabled = bool(data.get("enabled"))
            if base.get("gallery", {}).get("enabled", True) and data.get("gallery_files"):
                cfg["gallery"] = store_gallery(data, Path(cfg["state_dir"]) / "gallery")
            else:
                cfg["gallery"] = {"enabled": False}
            validate_config(cfg, need_remote=enabled)
        except Exception as exc:
            self.error = str(exc)[:300]
            if self.cfg is None:
                raise
            LOG.warning("Photobooth-Einstellungen nicht uebernommen, bisherige bleiben aktiv: %s", self.error)
            return self.cfg
        changed = self.cfg is None or (self.enabled, self.cfg.get("remote_dir")) != (enabled, cfg["remote_dir"])
        self.cfg, self.enabled, self.error = cfg, enabled, ""
        if changed:
            LOG.info("Photobooth-Einstellungen: Upload %s, Ziel %s", "an" if enabled else "aus", cfg["remote_dir"])
        return cfg


def endpoint_id(cfg):
    r = cfg["remote"]
    fields = [r["protocol"], r["host"], int(r.get("port", 22 if r["protocol"] == "sftp" else 21)), r["username"]]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def safe_error(exc, cfg):
    message = type(exc).__name__ + ": " + str(exc)
    for key in ("password", "key_passphrase"):
        secret = cfg["remote"].get(key)
        if secret:
            message = message.replace(secret, "[redacted]")
    return message.replace("\n", " ").replace("\r", " ")[:600]


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def snapshot(source, destination):
    """Copy while hashing; never retain hardlinks to mutable source images."""
    digest = hashlib.sha256()
    with source.open("rb") as src, destination.open("xb") as dst:
        before = os.fstat(src.fileno())
        while True:
            chunk = src.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
        after = os.fstat(src.fileno())
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise RuntimeError("Datei wurde beim Einreihen geaendert: " + source.name)
    if before.st_size == 0:
        raise RuntimeError("Leere Datei: " + source.name)
    return digest.hexdigest(), before.st_size


class Queue:
    def __init__(self, cfg):
        self.cfg = cfg
        self.root = Path(cfg["state_dir"])
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.spool = self.root / "spool"
        self.spool.mkdir(mode=0o700, exist_ok=True)
        self.db = sqlite3.connect(self.root / "queue.sqlite3", timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY, signature TEXT NOT NULL UNIQUE,
                endpoint TEXT NOT NULL, remote_dir TEXT NOT NULL,
                filename TEXT NOT NULL, spool TEXT NOT NULL, created REAL NOT NULL,
                image_sha TEXT NOT NULL, thumb_sha TEXT NOT NULL,
                image_size INTEGER NOT NULL, thumb_size INTEGER NOT NULL,
                image_done INTEGER NOT NULL DEFAULT 0,
                thumb_done INTEGER NOT NULL DEFAULT 0,
                image_tmp TEXT NOT NULL DEFAULT '', thumb_tmp TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                next_try REAL NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '', finished REAL
            );
            CREATE INDEX IF NOT EXISTS jobs_due ON jobs(state, next_try, id);
            CREATE INDEX IF NOT EXISTS jobs_filename ON jobs(endpoint, remote_dir, filename, state, id);
        """)
        # Upgrade existing queues in place, including queues still holding v1.0 jobs.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(jobs)")}
            if "gallery" not in columns:
                self.db.execute("ALTER TABLE jobs ADD COLUMN gallery TEXT NOT NULL DEFAULT '{}'")
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def close(self):
        self.db.close()

    def enqueue(self, filename, force=False):
        if not NAME.fullmatch(filename):
            raise ValueError("Nur ein JPG-/JPEG-/PNG-Dateiname ohne Verzeichnispfad ist erlaubt")
        sources = [Path(self.cfg[key]) / filename for key in ("images_dir", "thumbs_dir")]
        for source, key in zip(sources, ("images_dir", "thumbs_dir")):
            if source.is_symlink() or source.resolve().parent != Path(self.cfg[key]).resolve():
                raise ValueError("Symlinks und Pfade ausserhalb des Bildverzeichnisses sind nicht erlaubt")
            if not source.is_file():
                raise FileNotFoundError("Foto oder Thumbnail fehlt: " + str(source))
        total_size = sum(p.stat().st_size for p in sources)
        gallery_sources = {}
        if self.cfg.get("gallery", {}).get("enabled", False):
            directory = Path(self.cfg["gallery"]["directory"])
            gallery_sources = {name: directory / name for name in GALLERY_FILES}
            total_size += sum(p.stat().st_size for p in gallery_sources.values())
        reserve = int(self.cfg.get("reserve_free_mb", 128)) * 1024 * 1024
        if shutil.disk_usage(self.spool).free < total_size + reserve:
            raise OSError("Zu wenig Platz fuer die Upload-Kopie; lokale Originale bleiben erhalten")
        token = uuid.uuid4().hex
        staged = self.spool / (".tmp-" + token)
        ready = self.spool / token
        staged.mkdir(mode=0o700)
        committed = False
        try:
            image_hash, image_size = snapshot(sources[0], staged / "image.bin")
            thumb_hash, thumb_size = snapshot(sources[1], staged / "thumb.bin")
            gallery = {}
            for name, source in gallery_sources.items():
                digest, size = snapshot(source, staged / ("gallery-" + name))
                gallery[name] = {"sha256": digest, "size": size}
            gallery_json = json.dumps(gallery, sort_keys=True)
            fields = [endpoint_id(self.cfg), self.cfg["remote_dir"], filename, image_hash, thumb_hash]
            fields.append(token)
            signature = hashlib.sha256(json.dumps(fields).encode()).hexdigest()
            sync_directory(staged)
            staged.rename(ready)
            sync_directory(self.spool)
            self.db.execute("BEGIN IMMEDIATE")
            try:
                previous = self.db.execute("""SELECT id,image_sha,thumb_sha,gallery FROM jobs
                    WHERE endpoint=? AND remote_dir=? AND filename=? ORDER BY id DESC LIMIT 1""",
                    (endpoint_id(self.cfg), self.cfg["remote_dir"], filename)).fetchone()
                if (not force and previous and previous["image_sha"] == image_hash
                        and previous["thumb_sha"] == thumb_hash and previous["gallery"] == gallery_json):
                    self.db.execute("COMMIT")
                    return previous["id"], False
                self.db.execute("""INSERT INTO jobs
                    (signature, endpoint, remote_dir, filename, spool, created,
                     image_sha, thumb_sha, image_size, thumb_size, gallery)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (signature, endpoint_id(self.cfg), self.cfg["remote_dir"], filename, token,
                     time.time(), image_hash, thumb_hash, image_size, thumb_size, gallery_json))
                inserted = True
                row = self.db.execute("SELECT id FROM jobs WHERE signature=?", (signature,)).fetchone()
                self.db.execute("COMMIT")
                committed = inserted
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            return row["id"], inserted
        finally:
            if not committed:
                shutil.rmtree(staged, ignore_errors=True)
                shutil.rmtree(ready, ignore_errors=True)

    def next_job(self):
        # A retry of an older edit must never overwrite a newer edit of the same image.
        return self.db.execute("""SELECT j.* FROM jobs j
            WHERE j.state='pending' AND j.next_try<=?
            AND NOT EXISTS (SELECT 1 FROM jobs older
                WHERE older.state='pending' AND older.id<j.id
                AND older.endpoint=j.endpoint AND older.remote_dir=j.remote_dir
                AND older.filename=j.filename)
            ORDER BY j.id LIMIT 1""", (time.time(),)).fetchone()

    def mark_part(self, job_id, part):
        if part not in ("image", "thumb"):
            raise ValueError("Unbekannter Teil")
        self.db.execute("UPDATE jobs SET " + part + "_done=1," + part + "_tmp='' WHERE id=?", (job_id,))

    def mark_temporary(self, job_id, part, token):
        if part not in ("image", "thumb"):
            raise ValueError("Unbekannter Teil")
        self.db.execute("UPDATE jobs SET " + part + "_tmp=? WHERE id=?", (token, job_id))

    def finish(self, job):
        self.db.execute("UPDATE jobs SET state='done',error='',finished=? WHERE id=?", (time.time(), job["id"]))
        shutil.rmtree(self.spool / job["spool"], ignore_errors=True)

    def fail(self, job, error):
        attempts = job["attempts"] + 1
        delay = min(300, 5 * (2 ** min(attempts - 1, 6)))
        self.db.execute("UPDATE jobs SET attempts=?,next_try=?,error=? WHERE id=?",
                        (attempts, time.time() + delay, error, job["id"]))
        return delay

    def cleanup_completed(self):
        # Recover disk space if the worker died after its successful database commit.
        for row in self.db.execute("SELECT spool FROM jobs WHERE state='done'"):
            directory = self.spool / row["spool"]
            if directory.exists():
                shutil.rmtree(directory)

    def status(self):
        counts = dict(self.db.execute("SELECT state,COUNT(*) FROM jobs GROUP BY state"))
        pending = self.db.execute("""SELECT id,filename,image_done,thumb_done,attempts,
            next_try,error,remote_dir FROM jobs WHERE state='pending' ORDER BY id LIMIT 20""").fetchall()
        size = self.db.execute("SELECT COALESCE(SUM(image_size+thumb_size),0) FROM jobs WHERE state='pending'").fetchone()[0]
        return {"pending": counts.get("pending", 0), "done": counts.get("done", 0),
                "pending_bytes": size, "jobs": [dict(row) for row in pending]}


class ReusingFTP_TLS(ftplib.FTP_TLS):
    """FTPS (explizites TLS), dessen Datenverbindungen die TLS-Sitzung der Steuerverbindung wiederverwenden.
    Viele Server (z. B. ProFTPD mit RequireSessionReuse, Shared-Hoster) lehnen Datenverbindungen sonst ab
    („522 SSL connection failed: session reuse required“); ftplib macht das von selbst nicht."""

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size


class FTPTransport:
    def __init__(self, cfg):
        self.cfg = cfg
        remote = cfg["remote"]
        timeout = float(cfg.get("network_timeout", 20))
        self.ftp = (ReusingFTP_TLS(context=ssl.create_default_context(), timeout=timeout)
                    if remote["protocol"] == "ftps" else ftplib.FTP(timeout=timeout))
        self.directories = set()
        try:
            self.ftp.connect(remote["host"], int(remote.get("port", 21)))
            self.ftp.login(remote["username"], remote.get("password", ""))
            if remote["protocol"] == "ftps":
                self.ftp.prot_p()
            self.ftp.set_pasv(bool(remote.get("passive", True)))
            self.home = self.ftp.pwd()
        except BaseException:
            self.close()
            raise

    def absolute(self, path):
        return str(PurePosixPath(self.home) / clean_path(path))

    def mkdirs(self, directory):
        directory = self.absolute(directory)
        if directory in self.directories:
            return
        current = "/"
        for part in PurePosixPath(directory).parts[1:]:
            current = str(PurePosixPath(current) / part)
            try:
                self.ftp.cwd(current)
            except ftplib.error_perm:
                self.ftp.mkd(current)
                self.ftp.cwd(current)
        self.directories.add(directory)

    def exists(self, remote_path):
        destination = self.absolute(remote_path)
        parent, name = str(PurePosixPath(destination).parent), PurePosixPath(destination).name
        try:
            return any(entry == name for entry, facts in self.ftp.mlsd(parent))
        except ftplib.error_perm as exc:
            if not str(exc).startswith(("500", "502", "504")):
                raise
            # A failed listing is not proof that a file is absent; propagate such errors.
            return any(PurePosixPath(entry.rstrip('/')).name == name for entry in self.ftp.nlst(parent))

    def upload(self, source, remote_path, token, only_if_missing=False):
        destination = self.absolute(remote_path)
        parent = str(PurePosixPath(destination).parent)
        self.mkdirs(parent)
        if only_if_missing and self.exists(destination):
            return False
        temporary = parent + "/.pb-" + token + ".part"
        with open(source, "rb") as stream:
            self.ftp.storbinary("STOR " + temporary, stream, blocksize=256 * 1024)
        # SIZE is not implemented by every FTP server. A successful STOR is still required.
        try:
            size = self.ftp.size(temporary)
        except ftplib.error_perm:
            size = None
        if size is not None and size != os.path.getsize(source):
            raise IOError("Server meldet eine unvollstaendige Datei")
        if only_if_missing and self.exists(destination):
            self.ftp.delete(temporary)
            return False
        self.ftp.rename(temporary, destination)
        return True

    def remove(self, remote_path):
        self.ftp.delete(self.absolute(remote_path))

    def close(self):
        with contextlib.suppress(Exception):
            self.ftp.close()


class SFTPTransport:
    def __init__(self, cfg):
        try:
            import paramiko
        except ImportError as exc:
            raise RuntimeError("SFTP braucht python3-paramiko (apt install python3-paramiko)") from exc
        remote = cfg["remote"]
        timeout = float(cfg.get("network_timeout", 20))
        self.client = paramiko.SSHClient()
        self.directories = set()
        try:
            self.client.load_system_host_keys()
            self.client.load_host_keys(remote.get("known_hosts", "/etc/photobooth-upload/known_hosts"))
            self.client.set_missing_host_key_policy(paramiko.RejectPolicy())
            self.client.connect(remote["host"], port=int(remote.get("port", 22)),
                                username=remote["username"], password=remote.get("password") or None,
                                key_filename=remote.get("key_file") or None,
                                passphrase=remote.get("key_passphrase") or None,
                                timeout=timeout, auth_timeout=timeout, banner_timeout=timeout,
                                allow_agent=False, look_for_keys=False)
            self.sftp = self.client.open_sftp()
            self.sftp.get_channel().settimeout(timeout)
            self.home = self.sftp.normalize(".")
        except BaseException:
            self.close()
            raise

    def absolute(self, path):
        return str(PurePosixPath(self.home) / clean_path(path))

    def mkdirs(self, directory):
        directory = self.absolute(directory)
        if directory in self.directories:
            return
        current = "/"
        for part in PurePosixPath(directory).parts[1:]:
            current = str(PurePosixPath(current) / part)
            try:
                self.sftp.stat(current)
            except FileNotFoundError:
                self.sftp.mkdir(current, mode=0o755)
        self.directories.add(directory)

    def exists(self, remote_path):
        try:
            self.sftp.lstat(self.absolute(remote_path))
            return True
        except FileNotFoundError:
            return False

    def upload(self, source, remote_path, token, only_if_missing=False):
        destination = self.absolute(remote_path)
        parent = str(PurePosixPath(destination).parent)
        self.mkdirs(parent)
        if only_if_missing and self.exists(destination):
            return False
        temporary = parent + "/.pb-" + token + ".part"
        self.sftp.put(str(source), temporary, confirm=True)
        self.sftp.chmod(temporary, 0o644)
        if only_if_missing:
            try:
                # Standard SFTP rename refuses to overwrite a concurrently created destination.
                self.sftp.rename(temporary, destination)
                return True
            except IOError:
                if not self.exists(destination):
                    raise
                self.sftp.remove(temporary)
                return False
        try:
            self.sftp.posix_rename(temporary, destination)
        except IOError as exc:
            if "unsupported" not in str(exc).lower():
                raise
            # Standard SFTP rename can publish new files; it must not delete an existing one.
            self.sftp.rename(temporary, destination)
        return True

    def remove(self, remote_path):
        self.sftp.remove(self.absolute(remote_path))

    def close(self):
        with contextlib.suppress(Exception):
            self.client.close()


def connect(cfg):
    return SFTPTransport(cfg) if cfg["remote"]["protocol"] == "sftp" else FTPTransport(cfg)


class Worker:
    def __init__(self, queue, factory=connect, settings=None):
        self.queue = queue
        self.factory = factory
        self.settings = settings
        self.transport = None
        self.transport_endpoint = None
        self.ready_galleries = set()
        self.stop = False

    def refresh(self):
        """Aktuelle Einstellungen uebernehmen. False = Upload in Photobooth ausgeschaltet."""
        if self.settings is None:
            return True
        cfg = self.settings.current()
        self.queue.cfg = cfg
        if not self.settings.enabled:
            self.close()
            return False
        if self.transport is not None and self.transport_endpoint != endpoint_id(cfg):
            self.close()  # Zugang geaendert: alte Verbindung nicht weiterverwenden
        return True

    def close(self):
        self.ready_galleries.clear()
        if self.transport:
            self.transport.close()
            self.transport = None

    def ensure_gallery(self, job):
        files = json.loads(job["gallery"])
        key = (job["endpoint"], job["remote_dir"])
        if not files or key in self.ready_galleries:
            return
        if set(files) != set(GALLERY_FILES):
            raise RuntimeError("Unvollstaendige Galeriedateien im Auftrag")
        self.transport.mkdirs(job["remote_dir"])
        # Config first; publish the entry page only after its dependency is available.
        for name in GALLERY_FILES:
            source = self.queue.spool / job["spool"] / ("gallery-" + name)
            if hashlib.sha256(source.read_bytes()).hexdigest() != files[name]["sha256"]:
                raise IOError("Galerie-Kopie ist beschaedigt: " + name)
            destination = str(PurePosixPath(job["remote_dir"]) / name)
            created = self.transport.upload(source, destination, uuid.uuid4().hex, only_if_missing=True)
            LOG.info("Galerie %s: %s %s", job["remote_dir"], name, "angelegt" if created else "bereits vorhanden")
        self.ready_galleries.add(key)

    def process_one(self):
        job = self.queue.next_job()
        if job is None:
            return False
        cfg = self.queue.cfg
        try:
            if job["endpoint"] != endpoint_id(cfg):
                raise RuntimeError("Auftrag gehoert zu einem anderen Server/Benutzer. Alten Zugang wiederherstellen und Queue leeren")
            if self.transport is None:
                self.transport = self.factory(cfg)
                self.transport_endpoint = endpoint_id(cfg)
            # Full image first: a published thumbnail always has its download already present.
            for part, folder in (("image", "images"), ("thumb", "thumbs")):
                if job[part + "_done"]:
                    continue
                source = self.queue.spool / job["spool"] / (part + ".bin")
                with source.open("rb") as stream:
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest() != job[part + "_sha"]:
                    raise IOError("Upload-Kopie ist beschaedigt: " + part)
                destination = str(PurePosixPath(job["remote_dir"]) / folder / job["filename"])
                if job[part + "_tmp"]:
                    previous = str(PurePosixPath(destination).parent / (".pb-" + job[part + "_tmp"] + ".part"))
                    with contextlib.suppress(OSError, ftplib.error_perm):
                        self.transport.remove(previous)
                # A killed FTP connection can still be writing buffered bytes server-side.
                # A new attempt must therefore never reuse the same temporary pathname.
                token = uuid.uuid4().hex
                self.queue.mark_temporary(job["id"], part, token)
                self.transport.upload(source, destination, token)
                self.queue.mark_part(job["id"], part)
                LOG.info("Auftrag %s: %s fertig (%s)", job["id"], folder, job["filename"])
            self.ensure_gallery(job)
            self.queue.finish(job)
        except Exception as exc:
            self.close()
            error = safe_error(exc, cfg)
            delay = self.queue.fail(job, error)
            LOG.warning("Auftrag %s: neuer Versuch in %ss: %s", job["id"], delay, error)
        return True

    def run(self, once=False):
        with open(self.queue.root / "worker.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Ein Upload-Worker laeuft bereits") from exc
            self.queue.cleanup_completed()
            last_work = time.monotonic()
            try:
                while not self.stop:
                    try:
                        active = self.refresh()
                    except Exception as exc:
                        LOG.error("Einstellungen nicht lesbar: %s", str(exc)[:300])
                        active = False
                    if not active:
                        if once:
                            return
                        time.sleep(5)
                        continue
                    if self.process_one():
                        last_work = time.monotonic()
                    else:
                        if time.monotonic() - last_work >= 30:
                            self.close()
                        if once:
                            return
                        time.sleep(float(self.queue.cfg.get("poll_seconds", 1)))
            finally:
                self.close()


def store_gallery(data, gallery_root, enabled=True, owner_of=None):
    """Galeriedateien inhaltsadressiert unter gallery_root/<sha256>/ ablegen (unveraenderlich, daher sicher teilbar)."""
    encoded = data.get("gallery_files", {})
    if set(encoded) != set(GALLERY_FILES):
        raise ValueError("Import hat keine vollstaendige Galerie geliefert")
    payloads = {name: base64.b64decode(encoded[name], validate=True) for name in GALLERY_FILES}
    if not all(payloads.values()):
        raise ValueError("Galeriedateien duerfen nicht leer sein")
    signature = hashlib.sha256(b''.join(name.encode() + b'\0' + payloads[name] for name in GALLERY_FILES)).hexdigest()
    gallery_root = Path(gallery_root)
    directory = gallery_root / signature
    if all((directory / name).is_file() and (directory / name).read_bytes() == payloads[name] for name in GALLERY_FILES):
        return {"enabled": enabled, "directory": str(directory)}
    owner = owner_of.stat() if owner_of is not None else None
    gallery_root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for folder in (gallery_root, directory):
        folder.mkdir(mode=0o750, exist_ok=True)
        folder.chmod(0o750)
        if owner is not None and os.geteuid() == 0:
            os.chown(folder, owner.st_uid, owner.st_gid)
    for name, content in payloads.items():
        fd, temporary = tempfile.mkstemp(prefix=".asset-", dir=directory)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, 0o640)
            if owner is not None and os.geteuid() == 0:
                os.chown(temporary, owner.st_uid, owner.st_gid)
            os.replace(temporary, directory / name)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
    sync_directory(directory)
    sync_directory(gallery_root)
    return {"enabled": enabled, "directory": str(directory)}


def configure(args):
    root = str(Path(args.photobooth_root).resolve())
    helper = Path(__file__).with_name("import-photobooth.php")
    output = Path(args.config).resolve()
    existing = {}
    if output.exists():
        with output.open(encoding="utf-8") as stream:
            existing = json.load(stream)
    web_user = args.web_user or existing.get("web_user", "www-data")
    privileges = {}
    if os.geteuid() == 0:
        account = pwd.getpwnam(web_user)
        if account.pw_uid != os.geteuid():
            privileges = {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": []}
    # A web-server-writable PHP config must not be evaluated as root during installation.
    command = ["php", str(helper), root]
    gallery_only = args.command == "prepare-gallery"
    if gallery_only:
        if not existing:
            raise ValueError("Zuerst eine Upload-Konfiguration erstellen")
        command.append("--gallery-only")
    result = subprocess.run(command, capture_output=True, text=True, timeout=15, **privileges)
    if result.returncode:
        # The helper only emits controlled error messages, never the credentials/configuration.
        raise RuntimeError(result.stderr.strip() or "Photobooth-Konfiguration konnte nicht gelesen werden")
    data = json.loads(result.stdout)
    if output.exists():
        cfg = existing
        # Retain custom transport options (known_hosts, key_file, timeout, passive).
        if not gallery_only:
            cfg.setdefault("remote", {}).update(data["remote"])
    else:
        cfg = {"version": 1, "state_dir": "/var/lib/photobooth-upload",
               "network_timeout": 20, "poll_seconds": 1, "reserve_free_mb": 128,
               "remote": data["remote"]}
    if not gallery_only:
        cfg.update(images_dir=root + "/data/images", thumbs_dir=root + "/data/thumbs",
                   remote_dir=data["remote_dir"], suggested_qr_url=data["suggested_qr_url"])
    cfg.update(photobooth_root=root, web_user=web_user)
    output.parent.mkdir(parents=True, mode=0o750, exist_ok=True)
    owner = output if output.exists() else output.parent
    cfg["gallery"] = store_gallery(data, output.parent / "gallery", cfg.get("gallery", {}).get("enabled", True), owner)
    fd, temporary = tempfile.mkstemp(prefix=".config-", dir=output.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(cfg, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        load_config(temporary)
        os.chmod(temporary, 0o640)
        if output.exists():
            old = output.stat()
            os.chown(temporary, old.st_uid, old.st_gid)
        os.replace(temporary, output)
        sync_directory(output.parent)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
    print("Galerie vorbereitet." if gallery_only else "Konfiguration und Galerie importiert. Photobooth selbst wurde nicht geaendert.")
    print("Remote-Ordner: " + cfg["remote_dir"])
    print("QR-Basisadresse (Dateiname anhaengen): " + cfg.get("suggested_qr_url", ""))


def check(cfg):
    # Exercise STOR/put and rename without touching existing photos or gallery files.
    if cfg.get("gallery", {}).get("enabled", False):
        for name in GALLERY_FILES:
            if not (Path(cfg["gallery"]["directory"]) / name).is_file():
                raise FileNotFoundError("Galerievorbereitung fehlt: 'prepare-gallery PHOTOBOOTH_PFAD' ausfuehren")
    transport = connect(cfg)
    try:
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory) / "probe"
            local.write_bytes(b"Photobooth async upload connection check\n")
            for folder in ("images", "thumbs"):
                token = uuid.uuid4().hex
                destination = str(PurePosixPath(cfg["remote_dir"]) / folder / (".pb-check-" + token))
                transport.upload(local, destination, token)
                transport.remove(destination)
                print(folder + ": Upload, Umbenennen und Entfernen der Testdatei erfolgreich")
            if cfg.get("gallery", {}).get("enabled", False):
                for name in GALLERY_FILES:
                    exists = transport.exists(str(PurePosixPath(cfg["remote_dir"]) / name))
                    print(name + (": bleibt erhalten" if exists else ": wird beim ersten Foto angelegt"))
    finally:
        transport.close()


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("configure", "prepare-gallery"):
        setup = sub.add_parser(name, help="Photobooth-Konfiguration bzw. nur die Galerie lokal vorbereiten")
        setup.add_argument("photobooth_root")
        setup.add_argument("--web-user", help="Benutzer fuer den PHP-Import; Standard www-data bzw. gespeicherter Wert")
    for name in ("enqueue", "enqueue-all"):
        command = sub.add_parser(name)
        if name == "enqueue":
            command.add_argument("filename")
        command.add_argument("--force", action="store_true", help="Auch bereits erledigte Bilder erneut senden")
    worker = sub.add_parser("worker")
    worker.add_argument("--once", action="store_true", help="Nur aktuell faellige Auftraege abarbeiten")
    status = sub.add_parser("status")
    status.add_argument("--json", action="store_true")
    sub.add_parser("check", help="Verbindung mit zwei eigenen, versteckten Testdateien pruefen")
    sub.add_parser("retry", help="Wartezeiten fehlgeschlagener Auftraege zuruecksetzen")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = None
    queue = None
    try:
        if args.command in ("configure", "prepare-gallery"):
            configure(args)
            return 0
        settings = Settings(args.config)
        cfg = settings.current()
        if args.command == "check":
            if not settings.enabled:
                print("Hinweis: Hintergrund-Upload ist in Photobooth ausgeschaltet (FTP-Upload oder 'Im Hintergrund hochladen' aus)")
            check(validate_config(cfg))
            return 0
        queue = Queue(cfg)
        if args.command == "enqueue":
            job_id, added = queue.enqueue(args.filename, args.force)
            print("Auftrag %s: %s" % (job_id, "eingereiht" if added else "bereits bekannt"))
        elif args.command == "enqueue-all":
            failures = 0
            for path in sorted(Path(cfg["images_dir"]).iterdir()):
                if NAME.fullmatch(path.name) and path.is_file():
                    try:
                        job_id, added = queue.enqueue(path.name, args.force)
                        print("%s: Auftrag %s (%s)" % (path.name, job_id, "neu" if added else "bekannt"))
                    except Exception as exc:
                        failures += 1
                        LOG.error("%s: %s", path.name, safe_error(exc, cfg))
            return 1 if failures else 0
        elif args.command == "worker":
            worker = Worker(queue, settings=settings)
            def stop(signum, frame):
                worker.stop = True
            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)
            worker.run(args.once)
        elif args.command == "retry":
            queue.db.execute("UPDATE jobs SET next_try=0 WHERE state='pending'")
            print("Ausstehende Auftraege sind wieder sofort faellig")
        elif args.command == "status":
            status = queue.status()
            status.update(enabled=settings.enabled, remote_dir=cfg.get("remote_dir", ""), settings_error=settings.error)
            if args.json:
                print(json.dumps(status, ensure_ascii=False, indent=2))
            else:
                print("Hintergrund-Upload: {} | Ziel: {}".format("an" if status["enabled"] else "AUS (in Photobooth ausgeschaltet)", status["remote_dir"] or "-"))
                print("Wartend: {pending} | Fertig: {done} | Upload-Kopien: {pending_bytes} Bytes".format(**status))
                for job in status["jobs"]:
                    print("#{id} {filename}: Foto={image_done} Thumbnail={thumb_done}, Fehlversuche={attempts} {error}".format(**job))
        return 0
    except Exception as exc:
        LOG.error("%s", safe_error(exc, cfg) if cfg else type(exc).__name__ + ": Einrichtung/Konfiguration fehlgeschlagen. " + str(exc))
        return 1
    finally:
        if queue:
            queue.close()


if __name__ == "__main__":
    sys.exit(main())
