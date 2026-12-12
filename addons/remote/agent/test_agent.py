"""Tests für den Agenten mit nachgebauter Box (echte Dateien im Temp-Ordner, PHP/Uploader simuliert)."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import photobooth_agent as pa


class FakeRunner:
    def __init__(self, box_root):
        self.root = Path(box_root)
        self.calls = []
        self.pending = 0
        self.frontend = True
        self.check_ok = True
        self.values = {"ftp[title]": "Weihnachtsfeier", "ftp[folder]": "bilder202611", "qr[url]": "https://x/bilder202611/weihnachtsfeier/",
                       "ftp[password]": {"secret": True, "set": True}, "start_screen[title]": "Alt"}
        self.apply_override = {}
        self.printer_connected = False
        self.remote = {"enabled": True, "server_url": "https://photobooth.local.example.net", "server_ip": "",
                       "poll_seconds": 30, "idle_seconds": 60, "archive_keep_days": 365}
        self.print_command = "lp -d Canon_SELPHY_CP1300 %s"

    def pbconfig(self, *sections):
        self.calls.append(("pbconfig",) + sections)
        return {"remotecontrol": dict(self.remote), "commands": {"print": self.print_command}}

    def php(self, script, stdin=None, timeout=120):
        self.calls.append(("php", script, stdin))
        if script == "export.php":
            return {"photobooth_version": "4.99.0", "sections": [{"key": "ftp", "settings": []}], "values": dict(self.values)}
        if script == "apply.php":
            payload = json.loads(stdin)
            cfg = self.root / "config" / "my.config.inc.php"
            cfg.write_text(cfg.read_text() + "\n// " + json.dumps(payload["changes"]))
            for k, v in payload["changes"].items():
                self.values[k] = self.apply_override.get(k, v)
            qr = None
            if payload.get("derive_qr"):
                base = self.values.get("ftp[website]", "").rstrip("/") + "/" if payload["derive_qr"] is True else payload["derive_qr"]
                qr = base + self.values["ftp[folder]"] + "/" + pa.slug(self.values["ftp[title]"]) + "/"
                self.values["qr[url]"] = qr
            return {"status": "success", "applied": list(payload["changes"]), "qr_url": qr}
        if script == "reset.php":
            for d in pa.MEDIA_DIRS:
                for p in (self.root / "data" / d).glob("*"):
                    p.unlink()
            (self.root / "data" / "db.txt").unlink(missing_ok=True)
            return {"status": "success"}
        raise AssertionError(script)

    def uploader(self, *args, as_web=True, timeout=120):
        self.calls.append(("uploader",) + args)
        if args[0] == "status":
            out = {"pending": self.pending, "done": 5, "pending_bytes": 1000 * self.pending,
                   "jobs": [{"id": 1, "attempts": 2, "error": "550 Permission denied"}] if self.pending else []}
            return subprocess.CompletedProcess(args, 0, json.dumps(out), "")
        if args[0] == "check":
            return subprocess.CompletedProcess(args, 0 if self.check_ok else 1, "OK" if self.check_ok else "", "" if self.check_ok else "Login fehlgeschlagen")
        return subprocess.CompletedProcess(args, 0, "", "")


    def text(self, *cmd, timeout=10):
        if cmd[0] == "lsusb":
            return "Bus 001 Device 004: ID 04a9:3145 Canon, Inc. EOS 450D\n"
        if cmd[:2] == ("lpstat", "-p"):
            return "printer Canon_SELPHY_CP1300 is idle.  enabled since x\n"
        return ""

    def http_ok(self, url):
        return self.frontend

    def http_json(self, url):
        return {"printer": "Canon_SELPHY_CP1300", "connected": self.printer_connected, "available": self.printer_connected}


class FakeApi:
    def __init__(self):
        self.reports = []
        self.polls = []
        self.jobs = []
        self.configured = None

    def configure(self, url, ip=""):
        self.configured = (url, ip)

    def post(self, path, body):
        if path == "/api/box/poll":
            self.polls.append(body)
            return {"need_export": False, "jobs": self.jobs, "poll_seconds": 30}
        self.reports.append((path, body))
        return {"ok": True}


class AgentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.root = t / "html"
        for d in pa.MEDIA_DIRS:
            (self.root / "data" / d).mkdir(parents=True)
        (self.root / "config").mkdir()
        (self.root / "config" / "my.config.inc.php").write_text("<?php return [];")
        (self.root / "package.json").write_text("{}")
        cfg = dict(pa.DEFAULTS)
        cfg.update({"photobooth_root": str(self.root), "state_dir": str(t / "state"), "archive_dir": str(t / "archiv"),
                    "gallery_base_url": "https://fotos.example.net/"})
        self.cfg = cfg
        self.run = FakeRunner(self.root)
        self.box = pa.Box(cfg, self.run)
        self.api = FakeApi()
        self.agent = pa.Agent(cfg, self.api, self.box)

    def tearDown(self):
        self.tmp.cleanup()

    def photo(self, name, age=3600):
        for d in ("images", "thumbs"):
            p = self.root / "data" / d / name
            p.write_bytes(b"x" * 100)
            os.utime(p, (time.time() - age, time.time() - age))
        (self.root / "data" / "db.txt").write_text('["%s"]' % name)

    def last(self):
        return self.api.reports[-1][1]

    # --- Grundlagen ---
    def test_slug_wie_photobooth(self):
        self.assertEqual(pa.slug("Firmen.Feier! Weihnachten"), "firmen-feier-weihnachten")
        self.assertEqual(pa.slug("Testfeier Müller & Co"), "testfeier-muller-co")
        self.assertEqual(pa.slug("!!!"), "n-a")

    def test_status(self):
        self.photo("a.jpg")
        self.photo("b.jpg")
        s = self.box.status()
        self.assertEqual(s["photos"], 2)
        self.assertTrue(s["camera"])
        self.assertGreaterEqual(s["idle_seconds"], 3500)
        self.assertTrue(s["upload"]["ok"])
        self.assertIs(s["printer_connected"], False)

    def test_poll_meldet_event(self):
        self.agent.tick()
        ev = self.api.polls[0]["status"]["event"]
        self.assertEqual(ev["folder"], "bilder202611")
        self.assertNotIn("ftp[password]", json.dumps(self.api.polls[0]))

    # --- Config-Auftrag ---
    def test_config_wartet_auf_ruhe(self):
        self.photo("a.jpg", age=5)
        self.agent.handle({"id": "j1", "type": "config", "payload": {"changes": {"ftp[title]": "Neu"}}}, "4.99.0")
        self.assertEqual(self.last()["state"], "waiting")
        self.assertFalse(any(c[1] == "apply.php" for c in self.run.calls if c[0] == "php"))

    def test_config_sofort_und_ftp_upload_pruefen(self):
        self.photo("a.jpg", age=5)
        job = {"id": "j1", "type": "config", "apply_now": True, "payload": {"changes": {"ftp[title]": "Sommerfest"}, "derive_qr": True}}
        self.agent.handle(job, "4.99.0")
        r = self.last()
        self.assertEqual(r["state"], "done", r)
        self.assertIn(("uploader", "check"), self.run.calls)
        self.assertNotIn("configure", [c[1] for c in self.run.calls if c[0] == "uploader"], "Uploader liest live, kein Import")
        self.assertTrue(any("sommerfest" in l for l in r["log"]))
        self.assertEqual(len(list((Path(self.cfg["state_dir"]) / "config-backups").iterdir())), 1)

    def test_config_ohne_ftp_kein_uploadtest(self):
        self.agent.handle({"id": "j1", "type": "config", "payload": {"changes": {"start_screen[title]": "Hallo"}}}, "4.99.0")
        self.assertEqual(self.last()["state"], "done")
        self.assertFalse(any(c[0] == "uploader" and c[1] == "check" for c in self.run.calls))

    def test_config_rollback_wenn_photobooth_kaputt(self):
        before = (self.root / "config" / "my.config.inc.php").read_text()
        self.run.frontend = False
        self.agent.handle({"id": "j1", "type": "config", "payload": {"changes": {"start_screen[title]": "Hallo"}}}, "4.99.0")
        self.assertEqual(self.last()["state"], "failed")
        self.assertEqual((self.root / "config" / "my.config.inc.php").read_text(), before)

    def test_config_hinweis_wenn_photobooth_korrigiert(self):
        self.run.apply_override = {"start_screen[title]": "anders"}
        self.agent.handle({"id": "j1", "type": "config", "payload": {"changes": {"start_screen[title]": "Hallo"}}}, "4.99.0")
        self.assertEqual(self.last()["state"], "done")
        self.assertTrue(self.last()["result"]["warnings"])

    def test_unbekannte_version_aendert_nichts(self):
        self.agent.handle({"id": "j1", "type": "config", "payload": {"changes": {"a": 1}}}, "5.0.0")
        self.assertEqual(self.last()["state"], "failed")
        self.assertFalse(any(c[0] == "php" and c[1] == "apply.php" for c in self.run.calls))

    def test_zu_viele_versuche(self):
        self.agent.handle({"id": "j1", "type": "config", "attempts": 3, "state": "running", "payload": {"changes": {"a": 1}}}, "4.99.0")
        self.assertEqual(self.last()["state"], "failed")

    # --- Neue Feier ---
    def test_neue_feier_wartet_auf_upload(self):
        self.photo("a.jpg")
        self.run.pending = 2
        self.agent.handle({"id": "e1", "type": "new-event", "payload": {"title": "Hochzeit", "folder": "bilder202612"}}, "4.99.0")
        r = self.last()
        self.assertEqual(r["state"], "waiting")
        self.assertIn("2 Fotos", r["message"])
        self.assertIn("550", r["message"])
        self.assertTrue((self.root / "data" / "images" / "a.jpg").exists())

    def test_neue_feier_komplett(self):
        self.photo("a.jpg")
        self.photo("b.jpg")
        job = {"id": "e1", "type": "new-event", "payload": {"title": "Hochzeit Anna & Tom", "folder": "bilder202612", "changes": {"start_screen[title]": "Hochzeit"}}}
        self.agent.handle(job, "4.99.0")
        r = self.last()
        self.assertEqual(r["state"], "done", r)
        arch = Path(self.cfg["archive_dir"])
        dirs = list(arch.iterdir())
        self.assertEqual(len(dirs), 1)
        self.assertTrue(dirs[0].name.endswith("_weihnachtsfeier"))
        self.assertTrue((dirs[0] / "images" / "a.jpg").exists())
        self.assertTrue((dirs[0] / "thumbs" / "b.jpg").exists())
        self.assertTrue((dirs[0] / "db.txt").exists())
        self.assertTrue((dirs[0] / "my.config.inc.php").exists())
        info = json.loads((dirs[0] / "info.json").read_text())
        self.assertEqual(info["photos"], 2)
        self.assertEqual(info["title"], "Weihnachtsfeier")
        self.assertEqual(list((self.root / "data" / "images").iterdir()), [])
        self.assertEqual(r["result"]["qr_url"], "https://fotos.example.net/bilder202612/hochzeit-anna-tom/")
        self.assertEqual(r["result"]["archived_photos"], 2)
        self.assertEqual(self.run.values["start_screen[title]"], "Hochzeit")
        order = [c[1] for c in self.run.calls if c[0] == "php" and c[1] != "export.php"]
        self.assertEqual(order, ["reset.php", "apply.php"])

    def test_qr_basis_aus_photobooth_website(self):
        self.cfg["gallery_base_url"] = ""  # Standard: Photobooth → FTP → Webseite
        self.run.values["ftp[website]"] = "https://fotos.example.net"
        self.agent.handle({"id": "e1", "type": "new-event", "payload": {"title": "Sommerfest", "folder": "bilder202707",
                           "changes": {"start_screen[subtitle]": "Juni 2027", "print[from_result]": True}}}, "4.99.0")
        r = self.last()
        self.assertEqual(r["state"], "done", r)
        self.assertEqual(r["result"]["qr_url"], "https://fotos.example.net/bilder202707/sommerfest/")
        self.assertEqual(self.run.values["start_screen[subtitle]"], "Juni 2027")
        self.assertIs(self.run.values["print[from_result]"], True)
        sent = json.loads([c for c in self.run.calls if c[:2] == ("php", "apply.php")][-1][2])
        self.assertIs(sent["derive_qr"], True)

    def test_neue_feier_ohne_fotos(self):
        self.agent.handle({"id": "e1", "type": "new-event", "payload": {"title": "Leer", "folder": "bilder202612"}}, "4.99.0")
        self.assertEqual(self.last()["state"], "done")
        self.assertFalse(Path(self.cfg["archive_dir"]).exists() and any(Path(self.cfg["archive_dir"]).iterdir()))

    def test_neue_feier_upload_test_fehlgeschlagen(self):
        self.run.check_ok = False
        self.agent.handle({"id": "e1", "type": "new-event", "payload": {"title": "X", "folder": "bilder202612"}}, "4.99.0")
        r = self.last()
        self.assertEqual(r["state"], "done")
        self.assertFalse(r["result"]["upload_ok"])
        self.assertIn("Hinweise", r["message"])

    def test_neue_feier_ungueltiger_ordner(self):
        self.agent.handle({"id": "e1", "type": "new-event", "payload": {"title": "X", "folder": "../x"}}, "4.99.0")
        self.assertEqual(self.last()["state"], "failed")

    def test_gleicher_archivname_wird_nummeriert(self):
        self.photo("a.jpg")
        n1, _ = self.box.archive_event("Feier", lambda m: None)
        self.photo("b.jpg")
        n2, _ = self.box.archive_event("Feier", lambda m: None)
        self.assertNotEqual(n1, n2)
        self.assertTrue(n2.endswith("-2"))

    # --- Einstellungen aus Photobooth ---
    def test_server_und_zeiten_kommen_aus_photobooth(self):
        self.run.remote.update(server_ip="192.0.2.15", idle_seconds=0, archive_keep_days=30, poll_seconds=45)
        busy, poll = self.agent.tick()
        self.assertEqual(self.api.configured, ("https://photobooth.local.example.net", "192.0.2.15"))
        self.assertEqual(poll, 45)
        self.assertEqual(self.cfg["archive_keep_days"], 30)
        self.assertEqual(self.cfg["idle_seconds"], 0)

    def test_fernsteuerung_aus_fragt_nicht_nach(self):
        self.run.remote["enabled"] = False
        busy, poll = self.agent.tick()
        self.assertEqual((busy, poll), (False, 60))
        self.assertEqual(self.api.polls, [])

    def test_drucker_aus_photobooth_befehl(self):
        self.assertEqual(self.box.printer(), "Canon_SELPHY_CP1300")
        self.assertEqual(pa.printer_from_command("lpr -PMeinDrucker %s"), "MeinDrucker")
        self.assertEqual(pa.printer_from_command("lp -o fit-to-page %s"), "")

    # --- Aufräumen ---
    def test_alte_archive_loeschen(self):
        arch = Path(self.cfg["archive_dir"])
        old = arch / "2025-01-01_alt"
        new = arch / "2026-11-20_neu"
        for d, days in ((old, 400), (new, 20)):
            d.mkdir(parents=True)
            created = time.strftime("%Y-%m-%dT%H:%M:%S+01:00", time.localtime(time.time() - days * 86400))
            (d / "info.json").write_text(json.dumps({"created": created}))
        removed = self.box.prune_archives()
        self.assertEqual(removed, ["2025-01-01_alt"])
        self.assertTrue(new.exists())


if __name__ == "__main__":
    unittest.main()
