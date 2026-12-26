"""Exercise release verification offline, using local downloads."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import published


class Published(unittest.TestCase):
    def test_distributions(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(published, "index_files") as index:
            dist = Path(tmp)
            out = dist / "download"
            out.mkdir()
            wheel = dist / "iva2k_site_hosting-1.0.0-py3-none-any.whl"
            source = dist / "iva2k_site_hosting-1.0.0.tar.gz"
            files = {}
            manifest = b""
            for file in (wheel, source):
                file.write_bytes(file.name.encode())
                digest = hashlib.sha256(file.read_bytes()).hexdigest()
                files[file.name] = {"url": file.as_uri(), "digests": {"sha256": digest}}
                manifest += f"{digest}  {file.name}\n".encode()
            (dist / "SHA256SUMS").write_bytes(manifest)
            index.return_value = files
            self.assertEqual(published.verify("testpypi", out, dist), (out / wheel.name, "1.0.0"))
            index.assert_called_once_with("testpypi", "1.0.0")
            with patch.object(published.subprocess, "check_output", return_value=manifest) as release:
                published.verify("pypi", out, dist)
                self.assertEqual((out / source.name).read_bytes(), source.read_bytes())
                release.return_value = b"wrong"
                with self.assertRaisesRegex(ValueError, "GitHub release"):
                    published.verify("pypi", out, dist)
            wheel.write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "Download differs"):
                published.verify("testpypi", out, dist)
            del files[source.name]
            with self.assertRaisesRegex(ValueError, "testpypi checksums"):
                published.verify("testpypi", out, dist)
