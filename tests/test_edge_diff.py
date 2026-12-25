import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from site_hosting import edge_diff


class Diff(unittest.TestCase):
    def test_compare(self):
        files = [("dynamic/routes.yml", b"a\n"), (".env", b"NEW=hidden\n")]
        edge_diff.add_manifest(files)
        with patch("subprocess.run") as run:
            for current, expected in (("a\n", 0), ("b\n", 1), (None, 1)):
                run.return_value.stdout = json.dumps({"dynamic/routes.yml": current, edge_diff.MANIFEST: "NEW\n"})
                log = io.StringIO()
                with redirect_stdout(log):
                    self.assertEqual(edge_diff.compare(["ssh", "server"], "~/site-edge", files), expected)
                self.assertNotIn("hidden", log.getvalue())
                self.assertNotIn(".env", run.call_args.args[0][-1])
            run.side_effect = subprocess.CalledProcessError(255, "ssh")
            self.assertEqual(edge_diff.compare(["ssh", "server"], "/missing", files), 2)
            self.assertEqual(run.call_count, 4)
