"""Behavior tests: durable queue, independent checkpoints and real FTP transfers."""
import concurrent.futures
import contextlib
import fcntl
import importlib.util
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upload

logging.getLogger("photobooth-upload").setLevel(logging.CRITICAL)
HAVE_FTP = importlib.util.find_spec("pyftpdlib") is not None
if HAVE_FTP:
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler, ThrottledDTPHandler
    from pyftpdlib.ioloop import IOLoop
    from pyftpdlib.log import config_logging
    from pyftpdlib.servers import FTPServer
    config_logging(level=logging.CRITICAL)


class FTPServerFixture:
    def __init__(self, root, port=0, throttle=False):
        authorizer = DummyAuthorizer()
        authorizer.add_user("booth", "test-password", str(root), perm="elradfmwMT")
        self.received = []
        fixture = self
        class Handler(FTPHandler):
            def on_file_received(self, file):
                fixture.received.append(file)
        Handler.authorizer = authorizer
        if throttle:
            class Slow(ThrottledDTPHandler):
                read_limit = 128 * 1024
            Handler.dtp_handler = Slow
        self.loop = IOLoop()
        self.server = FTPServer(("127.0.0.1", port), Handler, ioloop=self.loop)
        self.port = self.server.socket.getsockname()[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
            kwargs={"timeout": 0.05, "handle_exit": False}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.close_all()
        self.thread.join(timeout=3)
        self.loop.close()


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for name in ("images", "thumbs", "remote"):
            (self.root / name).mkdir()
        self.cfg = {"version": 1, "state_dir": str(self.root / "state"),
            "images_dir": str(self.root / "images"), "thumbs_dir": str(self.root / "thumbs"),
            "remote_dir": "/event-one", "reserve_free_mb": 0, "network_timeout": 1,
            "poll_seconds": 0.1,
            "remote": {"protocol": "ftp", "host": "127.0.0.1", "port": 12345,
                       "username": "booth", "password": "test-password"}}
        self.q = upload.Queue(self.cfg)
        self.worker = None
        self.server = None

    def tearDown(self):
        if self.worker:
            self.worker.close()
        self.q.close()
        if self.server:
            self.server.close()
        self.temp.cleanup()

    def photo(self, name="one.jpg", value=b"image", thumbnail=b"thumb"):
        (self.root / "images" / name).write_bytes(value)
        (self.root / "thumbs" / name).write_bytes(thumbnail)
        return name

    def ftp(self, port=0, throttle=False):
        self.server = FTPServerFixture(self.root / "remote", port, throttle)
        self.cfg["remote"]["port"] = self.server.port
        self.worker = upload.Worker(self.q)

    def drain(self):
        count = 0
        while self.worker.process_one():
            count += 1
            self.assertLess(count, 1000)

    def test_duplicate_hooks_and_reverting_an_edit(self):
        name = self.photo()
        first, added = self.q.enqueue(name)
        self.assertTrue(added)
        self.assertEqual(self.q.enqueue(name), (first, False))
        self.photo(value=b"edited")
        self.assertTrue(self.q.enqueue(name)[1])
        self.photo()
        self.assertTrue(self.q.enqueue(name)[1])
        self.assertEqual(self.q.status()["pending"], 3)

    def test_missing_thumbnail_and_bad_names_do_not_create_jobs(self):
        self.photo()
        (self.root / "thumbs" / "one.jpg").unlink()
        with self.assertRaises(FileNotFoundError):
            self.q.enqueue("one.jpg")
        for name in ("../one.jpg", "a\n.jpg", "one.jpg;touch /tmp/no", "test.mp4"):
            with self.assertRaises(ValueError):
                self.q.enqueue(name)
        self.assertEqual(self.q.status()["pending"], 0)

    def test_snapshot_survives_original_deletion_and_modification(self):
        self.q.enqueue(self.photo())
        job = self.q.next_job()
        self.photo(value=b"changed in place")
        (self.root / "thumbs" / "one.jpg").unlink()
        directory = self.q.spool / job["spool"]
        self.assertEqual((directory / "image.bin").read_bytes(), b"image")
        self.assertEqual((directory / "thumb.bin").read_bytes(), b"thumb")
        self.q.close()
        self.q = upload.Queue(self.cfg)
        self.assertEqual(self.q.status()["pending"], 1)

    def test_second_worker_is_rejected(self):
        with open(self.q.root / "worker.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, "bereits"):
                upload.Worker(self.q).run(once=True)

    def test_concurrent_photo_hooks(self):
        names = [self.photo("%02d.jpg" % i) for i in range(20)]
        def enqueue(name):
            q = upload.Queue(self.cfg)
            try:
                return q.enqueue(name)
            finally:
                q.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(enqueue, names + names))
        self.assertEqual(sum(added for _, added in results), 20)
        self.assertEqual(self.q.status()["pending"], 20)
        self.assertEqual(len(list(self.q.spool.iterdir())), 20)

    def test_endpoint_change_cannot_redirect_queued_photos(self):
        self.q.enqueue(self.photo())
        self.cfg["remote"]["host"] = "different.invalid"
        self.worker = upload.Worker(self.q, factory=lambda cfg: self.fail("No connection expected"))
        self.worker.process_one()
        self.assertIn("anderen Server", self.q.status()["jobs"][0]["error"])

    def test_error_logs_and_status_redact_password(self):
        self.q.enqueue(self.photo())
        def fail(cfg):
            raise RuntimeError("failed with test-password")
        self.worker = upload.Worker(self.q, fail)
        self.worker.process_one()
        self.assertNotIn("test-password", json.dumps(self.q.status()))
        self.assertIn("redacted", json.dumps(self.q.status()))

    def test_retry_of_old_edit_cannot_overwrite_a_new_edit(self):
        self.q.enqueue(self.photo(value=b"old"))
        old = self.q.next_job()
        self.q.fail(old, "offline")
        self.q.enqueue(self.photo(value=b"new"))
        self.assertIsNone(self.q.next_job())
        other_id, _ = self.q.enqueue(self.photo("other.jpg"))
        self.assertEqual(self.q.next_job()["id"], other_id)

    @unittest.skipUnless(HAVE_FTP, "pyftpdlib needed for integration tests")
    def test_real_ftp_batch_and_event_directory_snapshot(self):
        self.ftp()
        expected = {}
        for i in range(12):
            name = "%02d.jpg" % i
            data, thumb = os.urandom(80000), os.urandom(5000)
            expected[name] = (data, thumb)
            self.q.enqueue(self.photo(name, data, thumb))
        self.cfg["remote_dir"] = "/event-two"
        self.q.enqueue(self.photo("next.jpg", b"next"))
        self.drain()
        self.assertEqual(self.q.status()["done"], 13)
        self.assertEqual(self.q.status()["pending"], 0)
        for name, (data, thumb) in expected.items():
            self.assertEqual((self.root / "remote/event-one/images" / name).read_bytes(), data)
            self.assertEqual((self.root / "remote/event-one/thumbs" / name).read_bytes(), thumb)
        self.assertEqual((self.root / "remote/event-two/images/next.jpg").read_bytes(), b"next")
        self.assertEqual(list(self.q.spool.iterdir()), [])
        self.assertEqual(list((self.root / "remote").rglob("*.part")), [])

    @unittest.skipUnless(HAVE_FTP, "pyftpdlib needed for integration tests")
    def test_thumbnail_retry_does_not_repeat_photo_upload(self):
        self.ftp()
        self.q.enqueue(self.photo())
        failed = []
        def factory(cfg):
            transport = upload.FTPTransport(cfg)
            original = transport.upload
            def put(source, path, token):
                if "/thumbs/" in path and not failed:
                    failed.append(True)
                    raise ConnectionResetError("simulated dropped thumbnail connection")
                return original(source, path, token)
            transport.upload = put
            return transport
        self.worker = upload.Worker(self.q, factory)
        self.worker.process_one()
        pending = self.q.status()["jobs"][0]
        self.assertEqual((pending["image_done"], pending["thumb_done"]), (1, 0))
        self.q.db.execute("UPDATE jobs SET next_try=0")
        self.worker.close()
        self.q.close()
        self.q = upload.Queue(self.cfg)
        self.worker = upload.Worker(self.q, factory)
        self.drain()
        self.assertEqual(self.q.status()["done"], 1)
        images = [name for name in self.server.received if "/images/" in name]
        self.assertEqual(len(images), 1)

    @unittest.skipUnless(HAVE_FTP, "pyftpdlib needed for integration tests")
    def test_offline_enqueue_and_recovery(self):
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        self.cfg["remote"]["port"] = port
        self.q.enqueue(self.photo())
        self.worker = upload.Worker(self.q)
        self.worker.process_one()
        self.assertEqual(self.q.status()["pending"], 1)
        self.assertEqual(self.q.status()["jobs"][0]["attempts"], 1)
        self.ftp(port)
        self.q.db.execute("UPDATE jobs SET next_try=0")
        self.drain()
        self.assertEqual(self.q.status()["done"], 1)

    @unittest.skipUnless(HAVE_FTP, "pyftpdlib needed for integration tests")
    def test_process_killed_during_transfer_restarts_without_partial_public_photo(self):
        self.ftp(throttle=True)
        self.cfg["network_timeout"] = 20
        payload = os.urandom(1024 * 1024)
        self.q.enqueue(self.photo(value=payload))
        config = self.root / "config.json"
        config.write_text(json.dumps(self.cfg))
        with (self.root / "worker.log").open("w") as log:
            process = subprocess.Popen([sys.executable, str(Path(upload.__file__)),
                "--config", str(config), "worker"], stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    partials = list((self.root / "remote").rglob("*.part"))
                    if partials and partials[0].stat().st_size > 0:
                        break
                    time.sleep(0.02)
                else:
                    self.fail("Transfer did not start")
                self.assertFalse((self.root / "remote/event-one/images/one.jpg").exists())
                process.kill()
                process.wait(timeout=5)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
        # Let the abandoned data connection close, then start the restarted worker.
        self.q.close()
        self.q = upload.Queue(self.cfg)
        self.worker = upload.Worker(self.q)
        self.drain()
        self.assertEqual(self.q.status()["done"], 1, self.q.status())
        self.assertEqual((self.root / "remote/event-one/images/one.jpg").read_bytes(), payload)
        self.assertEqual((self.root / "remote/event-one/thumbs/one.jpg").read_bytes(), b"thumb")


if __name__ == "__main__":
    unittest.main(verbosity=2)
