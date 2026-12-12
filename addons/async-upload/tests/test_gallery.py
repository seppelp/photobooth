"""Creation, preservation and recovery of gallery files using a real FTP server."""
import contextlib
import io
import json
from pathlib import Path
import unittest

import test_upload as queue_tests
import upload


@unittest.skipUnless(queue_tests.HAVE_FTP, 'pyftpdlib needed for integration tests')
class GalleryTest(unittest.TestCase):
    def setUp(self):
        queue_tests.QueueTest.setUp(self)
        self.assets = self.root / 'assets'
        self.assets.mkdir()
        self.set_gallery('first')
        queue_tests.QueueTest.ftp(self)

    tearDown = queue_tests.QueueTest.tearDown
    photo = queue_tests.QueueTest.photo
    drain = queue_tests.QueueTest.drain

    def set_gallery(self, title):
        (self.assets / 'index.php').write_bytes(('index ' + title).encode())
        (self.assets / 'config.inc.php').write_bytes(('config ' + title).encode())
        self.cfg['gallery'] = {'enabled': True, 'directory': str(self.assets)}

    def test_new_gallery_is_created_once_after_photo_pair(self):
        self.q.enqueue(self.photo())
        self.q.enqueue(self.photo('two.jpg'))
        self.drain()
        parent = self.root / 'remote/event-one'
        self.assertEqual((parent / 'index.php').read_bytes(), b'index first')
        self.assertEqual((parent / 'config.inc.php').read_bytes(), b'config first')
        self.assertTrue((parent / 'images/one.jpg').exists())
        self.assertTrue((parent / 'thumbs/one.jpg').exists())
        received = [Path(name) for name in self.server.received]
        gallery_transfers = [path for path in received if path.parent == parent]
        self.assertEqual(len(gallery_transfers), 2)
        self.assertEqual(received[0].parent.name, 'images')
        self.assertEqual(received[1].parent.name, 'thumbs')
        self.assertEqual(self.q.status()['done'], 2)

    def test_connection_check_reports_missing_and_existing_without_creating_gallery(self):
        parent = self.root / 'remote/event-one'
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            upload.check(self.cfg)
        self.assertIn('index.php: wird beim ersten Foto angelegt', output.getvalue())
        self.assertCountEqual(list(parent.rglob('*')), [parent / 'images', parent / 'thumbs'])
        (parent / 'index.php').write_bytes(b'keep me')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            upload.check(self.cfg)
        self.assertIn('index.php: bleibt erhalten', output.getvalue())
        self.assertEqual((parent / 'index.php').read_bytes(), b'keep me')
        self.assertFalse((parent / 'config.inc.php').exists())

    def test_existing_files_are_not_overwritten_after_restart(self):
        parent = self.root / 'remote/event-one'
        parent.mkdir()
        for name in upload.GALLERY_FILES:
            (parent / name).write_bytes(b'existing custom file')
        self.q.enqueue(self.photo())
        self.drain()
        self.worker.close()
        self.q.enqueue(self.photo('two.jpg'))
        self.drain()
        for name in upload.GALLERY_FILES:
            self.assertEqual((parent / name).read_bytes(), b'existing custom file')
        self.assertEqual([p for p in self.server.received if Path(p).parent == parent], [])

    def test_partially_existing_gallery_only_fills_missing_file(self):
        for existing in upload.GALLERY_FILES:
            with self.subTest(existing=existing):
                name = existing.replace('.', '-')
                self.cfg['remote_dir'] = '/' + name
                parent = self.root / 'remote' / name
                parent.mkdir()
                (parent / existing).write_bytes(b'keep me')
                self.q.enqueue(self.photo())
                self.drain()
                self.assertEqual((parent / existing).read_bytes(), b'keep me')
                for asset in upload.GALLERY_FILES:
                    self.assertTrue((parent / asset).exists())

    def test_failure_between_config_and_index_recovers_without_reuploading_photos(self):
        failed = []
        def factory(cfg):
            transport = upload.FTPTransport(cfg)
            put = transport.upload
            def upload_file(source, path, token, only_if_missing=False):
                if path.endswith('/index.php') and not failed:
                    failed.append(True)
                    raise ConnectionResetError('lost connection before entry page')
                return put(source, path, token, only_if_missing)
            transport.upload = upload_file
            return transport
        self.worker = upload.Worker(self.q, factory)
        self.q.enqueue(self.photo())
        self.worker.process_one()
        parent = self.root / 'remote/event-one'
        self.assertTrue((parent / 'config.inc.php').exists())
        self.assertFalse((parent / 'index.php').exists())
        self.assertEqual(self.q.status()['pending'], 1)
        self.q.db.execute('UPDATE jobs SET next_try=0')
        self.worker.close()
        self.worker = upload.Worker(self.q)
        self.drain()
        self.assertEqual(self.q.status()['done'], 1)
        self.assertTrue((parent / 'index.php').exists())
        image_transfers = [p for p in self.server.received if Path(p).parent.name == 'images']
        self.assertEqual(len(image_transfers), 1)

    def test_gallery_snapshot_survives_event_and_local_template_changes(self):
        self.q.enqueue(self.photo())
        self.cfg['remote_dir'] = '/event-two'
        self.set_gallery('second')
        self.q.enqueue(self.photo('two.jpg'))
        self.drain()
        for directory, title in [('event-one', 'first'), ('event-two', 'second')]:
            self.assertEqual((self.root / 'remote' / directory / 'index.php').read_bytes(), ('index ' + title).encode())
            self.assertEqual((self.root / 'remote' / directory / 'config.inc.php').read_bytes(), ('config ' + title).encode())

    def test_listing_error_is_not_treated_as_missing_gallery(self):
        parent = self.root / 'remote/event-one'
        parent.mkdir()
        (parent / 'index.php').write_bytes(b'existing')
        def factory(cfg):
            transport = upload.FTPTransport(cfg)
            def denied(path):
                raise PermissionError('directory listing denied')
            transport.exists = denied
            return transport
        self.worker = upload.Worker(self.q, factory)
        self.q.enqueue(self.photo())
        self.drain()
        self.assertEqual((parent / 'index.php').read_bytes(), b'existing')
        self.assertEqual(self.q.status()['pending'], 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
