"""Exercise the edge server's checkout logic against local fixture releases only."""

import runpy
import subprocess
import tempfile
from pathlib import Path

step = runpy.run_path("edge/deploy.py")
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    repo = root / "fixture"
    target = root / "installed"

    def git(*args, cwd=repo):
        return subprocess.check_output(["git", "-C", cwd, *args], text=True).strip()

    repo.mkdir()
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.test")
    for version in ("1.0.0", "1.1.0"):
        (repo / "version").write_text(version)
        (repo / "bin").mkdir(exist_ok=True)
        cli = repo / "bin/site-hosting"
        cli.write_text("#!/bin/sh\nexit 0\n")
        cli.chmod(0o755)
        git("add", ".")
        git("commit", "-qm", version)
        git("tag", "v" + version)
    git("clone", "-q", str(repo), str(target))

    def script(mode, ref, allow=0):
        body = step["SERVER_SCRIPT_BODY"].replace("/usr/local/bin/site-hosting", str(root / "link"))
        command = f"""
DIR={target}
REPO={repo}
REF={ref}
ALLOW_BACK={allow}
TARGET={git("rev-parse", ref)}
LISTEN=127.0.0.1:880
{body}
PACKAGES=""
MODULES=""
{mode}
"""
        return subprocess.check_output(["bash", "-c", command], text=True)

    assert "ahead" in script("inspect_repo", "v1.0.0")
    assert "-1.1.0" in script("review", "v1.0.0", 1)
    assert git("branch", "--show-current", cwd=target) == "main"
    script("apply", "v1.0.0", 1)
    assert (target / "version").read_text() == "1.0.0"
    assert "+1.1.0" in script("review", "v1.1.0")
    script("apply", "v1.1.0")
    assert (target / "version").read_text() == "1.1.0"
