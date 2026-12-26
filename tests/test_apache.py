import argparse
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from site_hosting import apache


class Status(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        for name in ("sites-available", "sites-enabled", "conf-enabled", "mods-available", "page"):
            (root / name).mkdir()
        self.root = root
        paths = dict(
            APACHE=root,
            PARK=root / "sites-available/park",
            LINK=root / "sites-available/park",
            PAGE=root / "page/index.html",
            PORTS=root / "ports.conf",
            STATUS=root / "mods-available/status.conf",
        )
        for name, path in paths.items():
            mock = patch.object(apache, name, path)
            mock.start()
            self.addCleanup(mock.stop)
        apache.PORTS.write_text("Listen 80\n")
        for path, text in apache.settings(880, None).items():
            path.write_bytes(text.encode())

    def status(self, page=None, stock=False):
        options = argparse.Namespace(port=880, page=page, reinstall=False, action="status")
        with contextlib.redirect_stdout(io.StringIO()), patch.object(apache, "stock", lambda path: stock):
            return apache.install(options)

    def test_kept_files(self):
        self.assertEqual(self.status(), 0)
        apache.PAGE.write_text("mine")
        self.assertEqual(self.status(), 0)
        apache.STATUS.write_text("changed")
        self.assertEqual(self.status(), apache.KEPT)
        self.assertEqual(self.status(stock=True), 1)

    def test_listener_elsewhere(self):
        (self.root / "conf-enabled/port.conf").write_text("Listen 127.0.0.1:880\n")
        apache.PORTS.write_text("Listen 80\n")
        self.assertEqual(apache.settings(880, None)[apache.PORTS], "# Listen 80\n")
        (self.root / "conf-enabled/port.conf").unlink()
        apache.PORTS.write_text("Listen 880 http\n")
        with contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(apache.settings(880, None)[apache.PORTS], "Listen 880 http\n")
        self.assertIn("other hosts", log.getvalue())
        apache.PORTS.write_text("Listen 8800\n")
        self.assertIn("Listen 127.0.0.1:880\n", apache.settings(880, None)[apache.PORTS])


if __name__ == "__main__":
    unittest.main()
