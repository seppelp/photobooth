"""Optional import checks against the actual Photobooth SlugUtility source."""
import json
import base64
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(os.environ.get("PHOTOBOOTH_SOURCE", "/nonexistent"))
PHP = shutil.which("php")
BUNDLE = Path(__file__).resolve().parents[1]


@unittest.skipUnless(PHP and (SOURCE / "src/Utility/SlugUtility.php").exists(),
                     "Set PHOTOBOOTH_SOURCE to a source checkout and provide PHP CLI for importer tests")
class ImportTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for directory in ("config", "src/Utility", "data/images", "data/thumbs"):
            (self.root / directory).mkdir(parents=True)
        shutil.copy2(SOURCE / "src/Utility/SlugUtility.php", self.root / "src/Utility")
        for relative in ("resources/template/index.php", "resources/lang/de.json", "resources/lang/en.json"):
            destination = self.root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(SOURCE / relative, destination)

    def tearDown(self):
        self.temp.cleanup()

    def run_import(self, content):
        (self.root / "config/my.config.inc.php").write_text(content)
        result = subprocess.run([PHP, str(BUNDLE / "import-photobooth.php"), str(self.root)],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_array_config_matches_real_slug_and_qr_template(self):
        data = self.run_import("""<?php return ['ftp' => [
            'type'=>'ftp', 'baseURL'=>'ftp.example.invalid', 'username'=>'booth',
            'password'=>'private-fixture-secret', 'baseFolder'=>'html',
            'folder'=>'fotobox', 'title'=>'Event Two',
            'website'=>'https://photos.example.invalid']];""")
        self.assertEqual(data["remote_dir"], "/html/fotobox/event-two")
        self.assertEqual(data["suggested_qr_url"], "https://photos.example.invalid/fotobox/event-two/images/")
        self.assertEqual(data["remote"]["password"], "private-fixture-secret")

    def test_legacy_config_assignments_and_backed_enum(self):
        data = self.run_import("""<?php
            enum TestType: string { case SFTP='sftp'; }
            $config['ftp']=['type'=>TestType::SFTP,'baseURL'=>'sftp.example.invalid',
            'username'=>'booth','port'=>2222,'folder'=>'','title'=>''];""")
        self.assertEqual(data["remote"]["protocol"], "sftp")
        self.assertEqual(data["remote"]["port"], 2222)
        self.assertEqual(data["remote_dir"], "/n-a/n-a")

    def test_configure_writes_private_config_without_printing_password(self):
        self.run_import("""<?php return ['ftp' => ['baseURL'=>'ftp.example.invalid',
            'username'=>'booth', 'password'=>'private-fixture-secret',
            'folder'=>'photos','title'=>'Party']];""")
        target = self.root / "new/config.json"
        result = subprocess.run([sys.executable, str(BUNDLE / "upload.py"),
            "--config", str(target), "configure", str(self.root),
            "--web-user", pwd.getpwuid(os.geteuid()).pw_name], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("private-fixture-secret", result.stdout + result.stderr)
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        self.assertEqual(json.loads(target.read_text())["remote_dir"], "/photos/party")
        gallery = json.loads(target.read_text())["gallery"]
        self.assertTrue(gallery["enabled"])
        for name in ("config.inc.php", "index.php"):
            asset = Path(gallery["directory"]) / name
            self.assertTrue(asset.is_file())
            self.assertEqual(asset.stat().st_mode & 0o777, 0o640)

    def test_gallery_renders_title_language_links_and_excludes_credentials(self):
        data = self.run_import("""<?php return [
            'ftp'=>['baseURL'=>'private-host.invalid','username'=>'private-user',
                'password'=>'private-fixture-secret','title'=>'Party <3'],
            'ui'=>['language'=>'de'], 'colors'=>['primary'=>'#123456']];""")
        gallery = self.root / 'published'
        gallery.mkdir()
        for name, payload in data['gallery_files'].items():
            contents = base64.b64decode(payload)
            (gallery / name).write_bytes(contents)
            for private in (b'private-host.invalid', b'private-user', b'private-fixture-secret'):
                self.assertNotIn(private, contents)
        for name in ('images', 'thumbs'):
            (gallery / name).mkdir()
            (gallery / name / 'one.jpg').write_bytes(b'image-bytes')
        result = subprocess.run([PHP, '-r', '''
            $_SERVER['HTTP_HOST']='photos.example.invalid';
            $_SERVER['REQUEST_URI']='/party/';
            $_SERVER['REQUEST_METHOD']='GET';
            require 'index.php';
        '''], cwd=gallery, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('Warning:', result.stdout)
        self.assertIn('<html lang="de">', result.stdout)
        self.assertIn('Party &lt;3', result.stdout)
        self.assertIn('#123456', result.stdout)
        self.assertIn('http://photos.example.invalid/party/thumbs/one.jpg', result.stdout)
        self.assertIn('http://photos.example.invalid/party/images/one.jpg', result.stdout)

    def test_selected_custom_template_is_used(self):
        template = self.root / 'custom.php'
        template.write_text('<?php echo "Custom gallery";')
        data = self.run_import("""<?php return ['ftp'=>['baseURL'=>'ftp.example.invalid',
            'username'=>'booth', 'template_location'=>'custom.php']];""")
        self.assertEqual(base64.b64decode(data['gallery_files']['index.php']), template.read_bytes())

    def test_prepare_gallery_preserves_manual_upload_settings(self):
        (self.root / 'config/my.config.inc.php').write_text("<?php return ['ftp'=>['title'=>'New Party']];")
        config = json.loads((BUNDLE / 'tests/fixtures/config.static.json').read_text())  # statischer Modus (ohne "source")
        config.pop('gallery')  # An existing v1.0 config has no gallery settings.
        target = self.root / 'upload-config.json'
        target.write_text(json.dumps(config))
        result = subprocess.run([sys.executable, str(BUNDLE / 'upload.py'), '--config', str(target),
            'prepare-gallery', str(self.root), '--web-user', pwd.getpwuid(os.geteuid()).pw_name],
            text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        updated = json.loads(target.read_text())
        for key in ('remote', 'remote_dir', 'images_dir', 'thumbs_dir', 'state_dir'):
            self.assertEqual(updated[key], config[key])
        self.assertTrue(updated['gallery']['enabled'])


if __name__ == "__main__":
    unittest.main(verbosity=2)
