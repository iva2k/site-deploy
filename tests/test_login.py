from argparse import Namespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from site_hosting import login


class Login(unittest.TestCase):
    def test_init(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
            patch.object(login, "confirm") as ask,
            patch.object(login.subprocess, "run") as run,
        ):
            args = Namespace(
                name="first", action="init", identity=None, host="example.com", port=None, user="operator"
            )
            folder = Path(tmp) / ".ssh"
            config = folder / "config"

            def execute(cmd, **kwargs):
                if cmd[0] == "ssh-keygen":
                    Path(cmd[-1]).touch(exist_ok=False)
                return Namespace(returncode=0)

            run.side_effect = execute
            login.manage(args)
            first = config.read_bytes()
            login.manage(args)
            self.assertEqual(ask.call_count, 1)
            self.assertEqual(config.read_bytes(), first)
            args.name = "second"
            login.manage(args)
            self.assertTrue(config.read_bytes().endswith(first))
            before = b"Host second\r\n    User operator\r\n" + first
            config.write_bytes(before)
            ask.side_effect = ValueError("declined")
            with self.assertRaises(ValueError):
                login.manage(args)
            self.assertEqual(config.read_bytes(), before)
            ask.side_effect = None
            login.manage(args)
            self.assertIn(before, [p.read_bytes() for p in folder.glob("config.bak-*")])
            args.action = "status"
            after = config.read_bytes()
            login.manage(args)
            self.assertEqual(after, config.read_bytes())
