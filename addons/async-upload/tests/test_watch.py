import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upload
import watch

class WatchTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for name in ('images', 'thumbs'):
            (self.root / name).mkdir()
        self.cfg = dict(version=1, state_dir=str(self.root / 'state'),
                        images_dir=str(self.root / 'images'), thumbs_dir=str(self.root / 'thumbs'),
                        remote_dir='/event', reserve_free_mb=0,
                        remote=dict(protocol='ftp', host='example.test', username='test'))
        self.q = upload.Queue(self.cfg)
        self.w = watch.Watcher(self.q)

    def tearDown(self):
        self.q.close()
        self.temp.cleanup()

    def photo(self, name='one.jpg', value=b'image'):
        (self.root / 'images' / name).write_bytes(value)
        (self.root / 'thumbs' / name).write_bytes(b'thumb')

    def count(self):
        return self.q.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]

    def test_initial_inventory_is_skipped_but_new_batch_is_queued_once(self):
        self.photo('old.jpg')
        self.w.scan(0)
        for i in range(20):
            self.photo(f'{i}.jpg')
        self.w.scan(1)
        self.w.scan(5)
        self.assertEqual(self.count(), 0)
        self.w.scan(6)
        self.w.scan(12)
        self.assertEqual(self.count(), 20)

    def test_missing_thumbnail_and_changing_photo_delay_enqueue(self):
        self.w.scan(0)
        (self.root / 'images/one.jpg').write_bytes(b'first')
        self.w.scan(1)
        self.w.scan(9)
        self.assertEqual(self.count(), 0)
        (self.root / 'thumbs/one.jpg').write_bytes(b'thumb')
        self.w.scan(10)
        (self.root / 'images/one.jpg').write_bytes(b'finished photo')
        self.w.scan(14)
        self.w.scan(15)
        self.assertEqual(self.count(), 0)
        self.w.scan(19)
        self.assertEqual(self.count(), 1)

    def test_restart_catches_offline_additions_and_edits(self):
        self.photo('old.jpg')
        self.w.scan(0)
        self.q.close()
        self.photo('old.jpg', b'edited')
        self.photo('new.jpg')
        self.q = upload.Queue(self.cfg)
        self.w = watch.Watcher(self.q)
        self.w.scan(10)
        self.w.scan(15)
        self.assertEqual(self.count(), 2)
        self.w = watch.Watcher(self.q)
        self.w.scan(20)
        self.w.scan(25)
        self.assertEqual(self.count(), 2)

    def test_enqueue_failure_is_retried(self):
        self.w.scan(0)
        self.photo()
        self.w.scan(1)
        with patch.object(self.q, 'enqueue', side_effect=OSError('disk full')):
            self.w.scan(6)
        self.assertEqual(self.count(), 0)
        self.w.scan(11)
        self.assertEqual(self.count(), 1)

    def test_crash_after_enqueue_before_watch_checkpoint_deduplicates(self):
        self.w.scan(0)
        self.photo()
        self.q.enqueue('one.jpg')
        self.w = watch.Watcher(self.q)
        self.w.scan(1)
        self.w.scan(6)
        self.assertEqual(self.count(), 1)

    def test_new_event_baselines_existing_photos(self):
        self.w.scan(0)
        self.photo()
        self.w.scan(1)
        self.w.scan(6)
        self.cfg['remote_dir'] = '/new-event'
        self.w = watch.Watcher(self.q)
        self.w.scan(10)
        self.w.scan(20)
        self.assertEqual(self.count(), 1)
        self.photo('new.jpg')
        self.w.scan(21)
        self.w.scan(26)
        row = self.q.db.execute('SELECT remote_dir FROM jobs ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(row[0], '/new-event')

    def test_empty_and_symlink_files_are_ignored(self):
        self.w.scan(0)
        self.photo(value=b'')
        (self.root / 'images/link.jpg').symlink_to(self.root / 'images/one.jpg')
        (self.root / 'thumbs/link.jpg').write_bytes(b'thumb')
        self.w.scan(1)
        self.w.scan(6)
        self.assertEqual(self.count(), 0)

if __name__ == '__main__':
    unittest.main()
