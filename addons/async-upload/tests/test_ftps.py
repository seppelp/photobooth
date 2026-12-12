"""FTPS: Datenverbindungen müssen die TLS-Sitzung der Steuerverbindung wiederverwenden."""
import ftplib
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upload  # noqa: E402


class FakeContext:
    def __init__(self):
        self.calls = []

    def wrap_socket(self, sock, **kwargs):
        self.calls.append(kwargs)
        return ("wrapped", sock)


class FtpsTest(unittest.TestCase):
    def make(self, prot_p):
        f = upload.ReusingFTP_TLS(context=FakeContext())
        f.host = "dd00000.kasserver.example"
        f.sock = mock.Mock(session="SITZUNG")
        f._prot_p = prot_p
        return f

    def test_datenverbindung_nutzt_sitzung_und_hostname(self):
        f = self.make(True)
        with mock.patch.object(ftplib.FTP, "ntransfercmd", return_value=("roh", 42)):
            conn, size = f.ntransfercmd("STOR x")
        self.assertEqual((conn, size), (("wrapped", "roh"), 42))
        self.assertEqual(f.context.calls, [{"server_hostname": "dd00000.kasserver.example", "session": "SITZUNG"}])

    def test_ohne_prot_p_unverschluesselt(self):
        f = self.make(False)
        with mock.patch.object(ftplib.FTP, "ntransfercmd", return_value=("roh", None)):
            conn, _ = f.ntransfercmd("LIST")
        self.assertEqual(conn, "roh")
        self.assertEqual(f.context.calls, [])

    def test_ftps_transport_waehlt_tls_klasse(self):
        cfg = {"remote": {"protocol": "ftps", "host": "h", "username": "u", "password": "p"}, "network_timeout": 5}
        with mock.patch.object(upload.ReusingFTP_TLS, "connect"), mock.patch.object(upload.ReusingFTP_TLS, "login"), \
                mock.patch.object(upload.ReusingFTP_TLS, "prot_p") as prot_p, mock.patch.object(upload.ReusingFTP_TLS, "pwd", return_value="/"):
            t = upload.FTPTransport(cfg)
        self.assertIsInstance(t.ftp, upload.ReusingFTP_TLS)
        prot_p.assert_called_once()


if __name__ == "__main__":
    unittest.main()
