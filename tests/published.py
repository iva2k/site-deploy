"""Verify both index files against CI, then install the exact published wheel with pipx."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


def index_files(target, version):
    host = {"testpypi": "test.pypi.org", "pypi": "pypi.org"}[target]
    url = f"https://{host}/pypi/iva2k-site-hosting/{version}/json"
    # A newly uploaded version may briefly return 404 or just the first file.
    for attempt in range(12):
        if attempt:
            time.sleep(5)
        try:
            with urllib.request.urlopen(url, timeout=15) as response:
                files = json.load(response)["urls"]
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            continue
        if len(files) >= 2:
            return {item["filename"]: item for item in files}
    raise RuntimeError(f"Both distributions did not appear at {url}")


def verify(target, directory, dist=Path("dist")):
    (wheel,) = dist.glob("*.whl")
    version = wheel.name.split("-")[1]
    manifest = (dist / "SHA256SUMS").read_bytes()
    if target == "pypi":
        release = subprocess.check_output(
            ["gh", "release", "download", f"v{version}", "-p", "SHA256SUMS", "-O", "-"]
        )
        if release != manifest:
            raise ValueError("GitHub release checksums differ from CI")
    files = index_files(target, version)
    expected = {name: digest for digest, name in (line.split() for line in manifest.decode().splitlines())}
    if {name: item["digests"]["sha256"] for name, item in files.items()} != expected:
        raise ValueError(f"{target} checksums differ from CI")
    for name, digest in expected.items():
        with urllib.request.urlopen(files[name]["url"], timeout=30) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Download differs from CI: {name}")
        (directory / name).write_bytes(data)
        print(digest, name)
    return directory / wheel.name, version


def install(wheel, version):
    # Only the project wheel comes from TestPyPI. Resolve dependencies on PyPI.
    folder = wheel.parent
    env = dict(os.environ, PIPX_HOME=str(folder / "pipx"), PIPX_BIN_DIR=str(folder / "bin"))
    subprocess.run([sys.executable, "-m", "pipx", "install", wheel], env=env, cwd=folder, check=True)
    cli = folder / "bin" / ("site-hosting.exe" if os.name == "nt" else "site-hosting")
    actual = subprocess.check_output([cli, "--version"], cwd=folder, text=True).strip()
    if actual != version:
        raise ValueError(f"Expected {version}, got {actual}")
    print("site-hosting", actual)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        if sys.argv[1:] == ["--check-rehearsal"]:
            verify("testpypi", Path(tmp))
        else:
            install(*verify(os.environ["TARGET"], Path(tmp)))
