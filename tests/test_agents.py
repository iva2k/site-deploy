from pathlib import Path
import tempfile
import unittest
from site_hosting.agents import update


class Agents(unittest.TestCase):
    def test_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            notes = root / "notes"
            notes.write_text("## This server\n{{HOST}}")
            with self.assertRaises(ValueError):
                update(root, notes)
            args = (root, notes, ["HOST=example.test"])
            self.assertEqual(update(*args, check=True), 1)
            update(*args)
            target = root / "AGENTS.md"
            old = target.stat().st_mtime_ns
            self.assertEqual(update(*args), 0)
            self.assertEqual(target.stat().st_mtime_ns, old)
            target.write_text("manual")
            with self.assertRaises(ValueError):
                update(*args)
