"""Real SFTP integration, including strict host-key checking."""
import errno
import importlib.util
import os
from pathlib import Path
import socket
import sys
import threading
import unittest

import test_upload as queue_tests
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upload

HAVE_SFTP = importlib.util.find_spec("paramiko") is not None
if HAVE_SFTP:
    import paramiko

    class Authentication(paramiko.ServerInterface):
        def check_auth_password(self, username, password):
            return (paramiko.AUTH_SUCCESSFUL if (username, password) == ("booth", "test-password")
                    else paramiko.AUTH_FAILED)

        def check_channel_request(self, kind, chanid):
            return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

        def get_allowed_auths(self, username):
            return "password"

    class Files(paramiko.SFTPServerInterface):
        def __init__(self, server, root):
            super().__init__(server)
            self.root = Path(root).resolve()

        def local(self, path):
            value = (self.root / path.lstrip("/")).resolve()
            if value != self.root and self.root not in value.parents:
                raise OSError(errno.EACCES, "outside root")
            return str(value)

        def stat(self, path):
            try:
                return paramiko.SFTPAttributes.from_stat(os.stat(self.local(path)))
            except OSError as exc:
                return paramiko.SFTPServer.convert_errno(exc.errno)

        lstat = stat

        def open(self, path, flags, attr):
            try:
                fd = os.open(self.local(path), flags, 0o644)
                stream = os.fdopen(fd, "wb" if flags & os.O_WRONLY else "rb")
                handle = paramiko.SFTPHandle(flags)
                handle.writefile = stream
                handle.readfile = stream
                return handle
            except OSError as exc:
                return paramiko.SFTPServer.convert_errno(exc.errno)

        def mkdir(self, path, attr):
            try:
                os.mkdir(self.local(path), 0o755)
                return paramiko.SFTP_OK
            except OSError as exc:
                return paramiko.SFTPServer.convert_errno(exc.errno)

        def remove(self, path):
            try:
                os.unlink(self.local(path))
                return paramiko.SFTP_OK
            except OSError as exc:
                return paramiko.SFTPServer.convert_errno(exc.errno)

        def posix_rename(self, oldpath, newpath):
            try:
                os.replace(self.local(oldpath), self.local(newpath))
                return paramiko.SFTP_OK
            except OSError as exc:
                return paramiko.SFTPServer.convert_errno(exc.errno)

        def rename(self, oldpath, newpath):
            try:
                destination = self.local(newpath)
                if os.path.exists(destination):
                    return paramiko.SFTP_FAILURE
                os.rename(self.local(oldpath), destination)
                return paramiko.SFTP_OK
            except OSError as exc:
                return paramiko.SFTPServer.convert_errno(exc.errno)

        def chattr(self, path, attr):
            try:
                paramiko.SFTPServer.set_file_attr(self.local(path), attr)
                return paramiko.SFTP_OK
            except OSError as exc:
                return paramiko.SFTPServer.convert_errno(exc.errno)


@unittest.skipUnless(HAVE_SFTP, "paramiko needed for SFTP integration tests")
class SFTPTest(unittest.TestCase):
    def setUp(self):
        # Share the fixture methods, without inheriting and repeating all queue tests.
        queue_tests.QueueTest.setUp(self)
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(5)
        self.listener.settimeout(0.1)
        self.running = True
        self.transports = []
        self.key = paramiko.RSAKey.generate(2048)
        port = self.listener.getsockname()[1]
        known = self.root / "known_hosts"
        known.write_text("[127.0.0.1]:%s %s %s\n" % (port, self.key.get_name(), self.key.get_base64()))
        self.cfg["remote"].update(protocol="sftp", port=port, known_hosts=str(known))
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while self.running:
            try:
                sock, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            transport = paramiko.Transport(sock)
            self.transports.append(transport)
            transport.add_server_key(self.key)
            transport.set_subsystem_handler("sftp", paramiko.SFTPServer, Files, root=self.root / "remote")
            try:
                transport.start_server(server=Authentication())
            except (paramiko.SSHException, EOFError):
                transport.close()

    def tearDown(self):
        self.running = False
        for transport in self.transports:
            transport.close()
        self.listener.close()
        self.thread.join(timeout=3)
        queue_tests.QueueTest.tearDown(self)

    def test_real_sftp_pair_and_atomic_update(self):
        for payload in (b"first image", b"edited image"):
            self.q.enqueue(queue_tests.QueueTest.photo(self, value=payload))
            self.worker = upload.Worker(self.q)
            queue_tests.QueueTest.drain(self)
            self.worker.close()
            self.assertEqual((self.root / "remote/event-one/images/one.jpg").read_bytes(), payload)
            self.assertEqual((self.root / "remote/event-one/thumbs/one.jpg").read_bytes(), b"thumb")
        self.assertEqual(self.q.status()["done"], 2)
        self.assertEqual(list((self.root / "remote").rglob("*.part")), [])

    def test_unknown_host_key_is_rejected(self):
        Path(self.cfg["remote"]["known_hosts"]).write_text("")
        self.q.enqueue(queue_tests.QueueTest.photo(self))
        self.worker = upload.Worker(self.q)
        self.worker.process_one()
        self.assertEqual(self.q.status()["pending"], 1)
        self.assertEqual(list((self.root / "remote").iterdir()), [])

    def test_gallery_initialization_and_existing_files_are_preserved(self):
        assets = self.root / 'assets'
        assets.mkdir()
        (assets / 'index.php').write_bytes(b'gallery index')
        (assets / 'config.inc.php').write_bytes(b'gallery config')
        self.cfg['gallery'] = {'enabled': True, 'directory': str(assets)}
        self.q.enqueue(queue_tests.QueueTest.photo(self))
        self.worker = upload.Worker(self.q)
        queue_tests.QueueTest.drain(self)
        published = self.root / 'remote/event-one'
        self.assertEqual((published / 'index.php').read_bytes(), b'gallery index')
        self.assertEqual((published / 'config.inc.php').read_bytes(), b'gallery config')
        (published / 'index.php').write_bytes(b'existing custom index')
        self.worker.close()
        self.q.enqueue(queue_tests.QueueTest.photo(self, 'two.jpg'))
        queue_tests.QueueTest.drain(self)
        self.assertEqual((published / 'index.php').read_bytes(), b'existing custom index')
        self.assertEqual(self.q.status()['done'], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
