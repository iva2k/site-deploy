from argparse import Namespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from site_hosting import login


class Login(unittest.TestCase):
    def test_status_shared_alias(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
            patch.object(
                login.subprocess, "check_output", return_value="hostname example.test\nport 2222\n"
            ) as get,
            patch.object(login.subprocess, "run") as run,
        ):
            config = Path(tmp) / ".ssh/config"
            config.parent.mkdir()
            before = b"Host first second\n    HostName example.test\n"
            config.write_bytes(before)
            args = Namespace(name="first", action="status", identity=None, host=None, port=2222, user=None)
            run.return_value.returncode = 0
            self.assertEqual(login.manage(args), 0)
            self.assertEqual(get.call_args.args[0][-4:], ["-p", "2222", "-G", "first"])
            self.assertEqual(run.call_args.args[0][-3:], ["BatchMode=yes", "first", "hostname"])
            run.return_value.returncode = 255
            self.assertEqual(login.manage(args), 1)
            self.assertEqual(config.read_bytes(), before)
            args.action = "init"
            with self.assertRaisesRegex(ValueError, "shared Host block"):
                login.manage(args)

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
