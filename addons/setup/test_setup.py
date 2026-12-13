"""Tests für fotobox_setup: Profil → Photobooth-Einstellungen (ohne System-Eingriffe)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fotobox_setup as fs  # noqa: E402

HERE = Path(__file__).resolve().parent


class SetupTest(unittest.TestCase):
    def profile(self, text):
        d = tempfile.mkdtemp()
        (Path(d) / "fotobox.toml").write_text(text)
        return fs.load_profile(d)

    def test_vorlage_ist_gueltig_und_vollstaendig(self):
        c = fs.photobooth_changes(fs.load_profile(HERE / "profil-vorlage"))
        self.assertEqual(c["commands[take_picture]"], "capture %s")
        self.assertEqual(c["picture[capture_lead_ms]"], 900)     # aus der Kamera-Vorlage
        self.assertEqual(c["preview[mode]"], "device_cam")
        self.assertEqual(c["preview[stop_time]"], 0)
        self.assertEqual(c["preview[flip]"], "flip-horizontal")
        self.assertIs(c["print[only_when_connected]"], True)
        self.assertIs(c["remotecontrol[enabled]"], False)
        self.assertNotIn("ftp[password]", c)

    def test_profil_ueberschreibt_kamera_vorlage(self):
        c = fs.photobooth_changes(self.profile('[kamera]\nvorlage = "canon-eos-450d"\nausloese_vorlauf_ms = 1200\n'))
        self.assertEqual(c["picture[capture_lead_ms]"], 1200)

    def test_nur_angegebene_abschnitte(self):
        c = fs.photobooth_changes(self.profile('[countdown]\nsekunden = 5\n'))
        self.assertEqual(c, {"picture[cntdwn_time]": 5})

    def test_galerie_muss_https_sein(self):
        with self.assertRaises(SystemExit):
            fs.photobooth_changes(self.profile('[upload]\naktiv = true\ngalerie_url = "http://x.example"\n'))

    def test_unbekannte_kamera(self):
        with self.assertRaises(SystemExit):
            self.profile('[kamera]\nvorlage = "gibt-es-nicht"\n')

    def test_einstellungsnamen_existieren_in_photobooth(self):
        import re
        known = set(re.findall(r"'name' => '([^']+)'", (HERE.parents[1] / "lib/configsetup.inc.php").read_text()))
        names = set(fs.photobooth_changes(fs.load_profile(HERE / "profil-vorlage")))
        self.assertEqual(names - known, set())


if __name__ == "__main__":
    unittest.main()
