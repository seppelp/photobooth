"""Live-Einstellungen aus Photobooth: kein Import-Schritt, Schalter wirken sofort, altes Ziel bleibt fuer alte Fotos."""
import base64
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upload  # noqa: E402
import watch  # noqa: E402

GALLERY = {"config.inc.php": base64.b64encode(b"<?php return [];").decode(), "index.php": base64.b64encode(b"<html>").decode()}


class FakePhotobooth:
    def __init__(self):
        self.calls = 0
        self.enabled = True
        self.folder = "bilder202611/feier-a"
        self.fail = False

    def __call__(self, root):
        self.calls += 1
        if self.fail:
            raise RuntimeError("Photobooth-Konfiguration konnte nicht gelesen werden")
        return {"enabled": self.enabled, "remote_dir": "/" + self.folder,
                "remote": {"protocol": "ftp", "host": "ftp.example.com", "port": 21, "username": "u", "password": "p"},
                "suggested_qr_url": "", "gallery_files": GALLERY}


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.root = t / "html"
        for d in ("config", "data/images", "data/thumbs"):
            (self.root / d).mkdir(parents=True)
        self.pbconfig = self.root / "config" / "my.config.inc.php"
        self.pbconfig.write_text("<?php return [];")
        self.path = t / "config.json"
        self.path.write_text(json.dumps({"version": 1, "source": "photobooth", "photobooth_root": str(self.root),
                                         "state_dir": str(t / "state"), "remote": {"passive": True}}))
        self.pb = FakePhotobooth()
        self.settings = upload.Settings(self.path, reader=self.pb)

    def tearDown(self):
        self.tmp.cleanup()

    def touch_config(self, text):
        self.pbconfig.write_text(text)
        st = self.pbconfig.stat()
        os.utime(self.pbconfig, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    def test_liest_photobooth_und_behaelt_eigene_optionen(self):
        cfg = self.settings.current()
        self.assertTrue(self.settings.enabled)
        self.assertEqual(cfg["remote_dir"], "/bilder202611/feier-a")
        self.assertEqual(cfg["remote"]["host"], "ftp.example.com")
        self.assertTrue(cfg["remote"]["passive"])
        self.assertEqual(cfg["images_dir"], str(self.root / "data/images"))
        self.assertTrue((Path(cfg["gallery"]["directory"]) / "index.php").is_file())
        self.assertTrue(cfg["gallery"]["directory"].startswith(cfg["state_dir"]))

    def test_nur_bei_aenderung_neu_lesen(self):
        self.settings.current()
        self.settings.current()
        self.assertEqual(self.pb.calls, 1)
        self.pb.folder = "bilder202612/feier-b"
        self.touch_config("<?php return ['ftp' => ['folder' => 'bilder202612']];")
        self.assertEqual(self.settings.current()["remote_dir"], "/bilder202612/feier-b")
        self.assertEqual(self.pb.calls, 2)

    def test_schalter_aus_ohne_zugang_ist_kein_fehler(self):
        self.pb.enabled = False
        orig = self.pb.__call__
        self.settings.reader = lambda root: {**orig(root), "remote": {}}
        self.settings.current()
        self.assertFalse(self.settings.enabled)

    def test_lesefehler_behaelt_letzte_gueltige_einstellungen(self):
        self.settings.current()
        self.pb.fail = True
        self.touch_config("<?php kaputt")
        cfg = self.settings.current()
        self.assertEqual(cfg["remote_dir"], "/bilder202611/feier-a")
        self.assertIn("nicht gelesen", self.settings.error)

    def test_worker_pausiert_wenn_ausgeschaltet(self):
        cfg = self.settings.current()
        queue = upload.Queue(cfg)
        try:
            worker = upload.Worker(queue, factory=lambda c: self.fail("keine Verbindung erwartet"), settings=self.settings)
            self.pb.enabled = False
            self.touch_config("<?php return ['ftp' => ['enabled' => false]];")
            self.assertFalse(worker.refresh())
            self.pb.enabled = True
            self.touch_config("<?php return ['ftp' => ['enabled' => true]];")
            self.assertTrue(worker.refresh())
        finally:
            queue.close()

    def test_waechter_neues_ziel_macht_vorhandene_fotos_zum_bestand(self):
        cfg = self.settings.current()
        queue = upload.Queue(cfg)
        try:
            w = watch.Watcher(queue, stable_seconds=0)
            for d in ("images", "thumbs"):
                (self.root / "data" / d / "a.jpg").write_bytes(b"x")
            w.scan(now=0)  # erster Start: a.jpg ist Bestand
            for d in ("images", "thumbs"):
                (self.root / "data" / d / "b.jpg").write_bytes(b"y")
            w.scan(now=1)
            w.scan(now=2)
            self.assertEqual([r["filename"] for r in queue.db.execute("SELECT filename FROM jobs")], ["b.jpg"])
            # Ordner im Adminpanel geaendert -> neues Ziel, a/b sind dort Bestand, c wird hochgeladen
            self.pb.folder = "bilder202612/feier-b"
            self.touch_config("<?php return ['ftp' => ['folder' => 'bilder202612']];")
            queue.cfg = self.settings.current()
            w.scan(now=3)
            for d in ("images", "thumbs"):
                (self.root / "data" / d / "c.jpg").write_bytes(b"z")
            w.scan(now=4)
            w.scan(now=5)
            rows = [(r["filename"], r["remote_dir"]) for r in queue.db.execute("SELECT filename,remote_dir FROM jobs ORDER BY id")]
            self.assertEqual(rows, [("b.jpg", "/bilder202611/feier-a"), ("c.jpg", "/bilder202612/feier-b")])
        finally:
            queue.close()


if __name__ == "__main__":
    unittest.main()
