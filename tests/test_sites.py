import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from site_hosting.sites import parse

BASE = "server: {host: example.test}\ndomains:\n  - name: example.test\n"


class Sites(unittest.TestCase):
    def test_bad(self):
        for extra in (
            "    foo: no",
            "  - name: www.example.test",
            "  - name: -x.test",
            "    name: x.com",
            "  - name: a.test\n    alias_of: example.test\n  - name: b.test\n    alias_of: a.test",
        ):
            with self.assertRaisesRegex(ValueError, "line [0-9]"):
                parse(BASE + extra)

    def test_single(self):
        site = parse(BASE + "    www: false\n    site: {repo: test/site, name: Example}").primary("example.test")
        self.assertEqual(site.names, ["example.test"])
        self.assertEqual(site.canonical, site.name)

    def test_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, extra in (("legacy", []), ("inventory", ["--sites", "-"])):
                subprocess.run(
                    [
                        sys.executable,
                        "edge/deploy.py",
                        "server",
                        "--config",
                        "tests/edge.yaml",
                        "--render-only",
                        Path(tmp) / name,
                        *extra,
                    ],
                    input=BASE.encode(),
                    stdout=subprocess.PIPE,
                    check=True,
                )
            for file in ["docker-compose.yml", "dynamic/routes.yml"]:
                self.assertEqual(
                    (Path(tmp) / "legacy" / file).read_bytes(), (Path(tmp) / "inventory" / file).read_bytes()
                )
