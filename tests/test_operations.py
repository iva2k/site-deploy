import contextlib
import io
import unittest
from unittest.mock import patch

from site_hosting import operations as ops
from site_hosting.sites import parse


class Operations(unittest.TestCase):
    def test_apply_skips_undeployed_sites(self):
        inventory = parse(
            "server: {host: server}\ndomains:\n"
            " - {name: pending.test, site: {name: P, repo: a/p}}\n"
            " - {name: live.test, site: {name: L, repo: a/l}}\n"
        )

        def deployed(domain, name, prefix):
            if domain.name == "pending.test":
                raise FileNotFoundError(name)

        with (
            patch.object(ops, "root_command", lambda: []),
            patch.object(ops, "terminal"),
            patch.object(ops, "deployed", deployed),
            patch.object(ops, "conf_current", lambda *a: False),
            patch("subprocess.run") as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(ops.apply(inventory, []), 0)
        self.assertEqual([call.args[0][-1] for call in run.call_args_list], ["live.test"])

    def test_dispatch_waits_for_a_new_workflow(self):
        answers = [None, '[{"databaseId": 1, "headSha": "abc", "conclusion": null, "event": "push"}]', ""]
        with patch.object(ops, "run"), patch.object(ops.time, "sleep"):
            ops.dispatch(lambda *a, **k: answers.pop(0), "a/b", "deploy.yml", "abc", push="folder")
        self.assertEqual(answers, [])


if __name__ == "__main__":
    unittest.main()
