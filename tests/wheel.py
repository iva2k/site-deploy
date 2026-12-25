"""Smoke-test the artifact outside the checkout, including all tracked resources."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import venv
import zipfile

root = Path.cwd()
(wheel,) = (root / "dist").glob("*.whl")
with zipfile.ZipFile(wheel) as archive:
    paths = subprocess.check_output(
        ["git", "ls-files", "edge", "examples", "scripts", "apache", "sites.EXAMPLE.yaml"], text=True
    )
    for name in paths.splitlines():
        if not name.endswith(".gitignore"):
            assert archive.read("site_hosting/data/" + name) == Path(name).read_bytes(), name

with tempfile.TemporaryDirectory(prefix="wheel test ") as tmp:
    folder = Path(tmp)
    venv.create(folder, with_pip=True)
    bin_dir = folder / ("Scripts" if os.name == "nt" else "bin")
    cli = bin_dir / ("site-hosting.exe" if os.name == "nt" else "site-hosting")
    subprocess.run([bin_dir / "python", "-m", "pip", "install", wheel], check=True, cwd=tmp)
    subprocess.run([cli, "--version"], check=True, cwd=tmp)
    for cmd, out in (([cli, "edge", "deploy"], "installed"), ([sys.executable, root / "edge/deploy.py"], "clone")):
        subprocess.run(
            [*cmd, "server", "--config", root / "tests/edge.yaml", "--render-only", out], cwd=tmp, check=True
        )
    for file in ("docker-compose.yml", "dynamic/routes.yml"):
        assert (folder / "installed" / file).read_bytes() == (folder / "clone" / file).read_bytes()
