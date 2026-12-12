#!/usr/bin/env python3
"""Local directory observer for the installed Photobooth upload queue."""
import argparse
import fcntl
import hashlib
import json
import logging
from pathlib import Path
import signal
import sys
import time

sys.path.insert(0, '/opt/photobooth-upload')
import upload

LOG = logging.getLogger('photobooth-watch')


class Watcher:
    def __init__(self, queue, stable_seconds=5):
        self.queue = queue
        self.stable_seconds = stable_seconds
        self.observed = {}
        queue.db.executescript('''
            CREATE TABLE IF NOT EXISTS watch_scopes (scope TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS watch_files (
                scope TEXT NOT NULL, filename TEXT NOT NULL, signature TEXT NOT NULL,
                PRIMARY KEY (scope, filename));
        ''')

    @property
    def cfg(self):
        # Immer die aktuellen Einstellungen der Queue (Settings aktualisiert sie live).
        return self.queue.cfg

    @property
    def scope(self):
        # Neues Ziel (Ordner/Titel/Zugang) = neuer Bereich: vorhandene Fotos gelten dort als Bestand.
        return hashlib.sha256(json.dumps([
            upload.endpoint_id(self.cfg), self.cfg['remote_dir'],
            self.cfg['images_dir'], self.cfg['thumbs_dir'],
        ]).encode()).hexdigest()

    def files(self):
        images = Path(self.cfg['images_dir'])
        thumbs = Path(self.cfg['thumbs_dir'])
        if not images.is_dir() or not thumbs.is_dir():
            raise FileNotFoundError('Foto- oder Thumbnail-Verzeichnis fehlt')
        result = {}
        for image in images.iterdir():
            if not upload.NAME.fullmatch(image.name):
                continue
            pair = (image, thumbs / image.name)
            try:
                if any(p.is_symlink() or not p.is_file() for p in pair):
                    continue
                stats = [p.stat() for p in pair]
                if any(s.st_size == 0 for s in stats):
                    continue
                result[image.name] = json.dumps([
                    [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]
                    for s in stats])
            except FileNotFoundError:
                continue
        return result

    def scan(self, now=None):
        now = time.monotonic() if now is None else now
        current = self.files()
        db = self.queue.db
        scope = self.scope
        if scope != getattr(self, '_last_scope', scope):
            self.observed.clear()
        self._last_scope = scope
        if not db.execute('SELECT 1 FROM watch_scopes WHERE scope=?', (scope,)).fetchone():
            db.execute('BEGIN IMMEDIATE')
            try:
                db.executemany('INSERT INTO watch_files VALUES (?,?,?)',
                               [(scope, name, sig) for name, sig in current.items()])
                db.execute('INSERT INTO watch_scopes VALUES (?)', (scope,))
                db.execute('COMMIT')
            except BaseException:
                db.execute('ROLLBACK')
                raise
            LOG.info('Erster Start fuer dieses Ziel: %s vorhandene Fotopaare als Bestand erfasst; neue und geaenderte Paare werden ueberwacht', len(current))
            return
        known = dict(db.execute('SELECT filename,signature FROM watch_files WHERE scope=?', (scope,)))
        for name in set(self.observed) - set(current):
            self.observed.pop(name, None)
        for name, signature in current.items():
            if known.get(name) == signature:
                self.observed.pop(name, None)
                continue
            previous = self.observed.get(name)
            if previous is None or previous[0] != signature:
                self.observed[name] = (signature, now)
                continue
            if now - previous[1] < self.stable_seconds:
                continue
            try:
                job, inserted = self.queue.enqueue(name)
                # Remember exactly the pre-copy observation. Concurrent edits remain
                # visible on the next scan; enqueue also checks each source during copy.
                db.execute('INSERT OR REPLACE INTO watch_files VALUES (?,?,?)',
                           (scope, name, signature))
                self.observed.pop(name, None)
                LOG.info('%s: Auftrag %s %s', name, job, 'eingereiht' if inserted else 'bereits bekannt')
            except Exception as exc:
                self.observed[name] = (signature, now)
                LOG.warning('%s: %s; erneuter Versuch folgt', name, upload.safe_error(exc, self.cfg))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default=upload.DEFAULT_CONFIG)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    settings = upload.Settings(args.config)
    cfg = settings.current()
    queue = upload.Queue(cfg)
    stopped = False
    def stop(*_):
        nonlocal stopped
        stopped = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        with (queue.root / 'watch.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            watcher = Watcher(queue)
            LOG.info('Ueberwachung gestartet: %s und %s', cfg['images_dir'], cfg['thumbs_dir'])
            while not stopped:
                try:
                    queue.cfg = settings.current()
                    if settings.enabled:
                        watcher.scan()
                except Exception as exc:
                    LOG.error('Scan fehlgeschlagen: %s', upload.safe_error(exc, queue.cfg))
                time.sleep(1)
    finally:
        queue.close()


if __name__ == '__main__':
    main()
