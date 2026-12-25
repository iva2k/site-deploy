"""Caller records must never modify a user's own server list."""

import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from site_hosting import edge_deploy as deploy


class Records(unittest.TestCase):
    def test_explicit_overrides(self):
        data = json.dumps(
            {"servers": [{"target": "server", "config": "old.yaml", "port": 2200, "remote_dir": "other"}]}
        )
        for target in (["server"], []):
            args = ["deploy.py", *target, "--servers", "-", "--config", "tests/edge.yaml", "--port", "2022"]
            with (
                patch.object(sys, "argv", args),
                patch.object(sys, "stdin", io.StringIO(data)),
                patch.object(deploy, "ask_yes", return_value=True),
                patch.object(deploy, "deploy_one", return_value=0) as perform,
                patch.object(deploy, "save_servers") as save,
                patch.object(deploy, "record_server") as record,
            ):
                self.assertEqual(deploy.main(), 0)
                options = perform.call_args.args[0]
                self.assertEqual(options.config, Path("tests/edge.yaml"))
                self.assertEqual(options.port, 2022)
                self.assertEqual(options.remote_dir, "other")
                record.assert_not_called()
                save.assert_not_called()

    def test_no_record(self):
        with (
            patch.object(sys, "argv", ["deploy.py", "server", "--no-record"]),
            patch.object(deploy, "deploy_one", return_value=0),
            patch.object(deploy, "record_server") as record,
        ):
            self.assertEqual(deploy.main(), 0)
            record.assert_not_called()
