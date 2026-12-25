"""Lint the checkout and every generated workflow layout on either platform."""

from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

missing = [name for name in ("shellcheck", "actionlint") if not shutil.which(name)]
if missing:
    sys.exit("Install on PATH: " + ", ".join(missing))
scripts = [
    p
    for pattern in (
        "scripts/*.sh",
        ".github/scripts/*.sh",
        ".github/actions/*/*.sh",
        "tests/*.sh",
        "tests/systemctl",
        "tests/bin/*",
        "tests/fail/*",
    )
    for p in Path(".").glob(pattern)
]
subprocess.run(["shellcheck", *scripts], check=True)


def lint(root):
    workflows = root / ".github/workflows"
    subprocess.run(["actionlint", "-ignore", r'specifying action "\$/', *workflows.glob("*.yml")], check=True)


lint(Path("."))
with tempfile.TemporaryDirectory() as tmp:
    for layout in ([], ["--site-root", "web", "--canonical", "apex"]):
        root = Path(tmp) / ("folder" if layout else "root")
        subprocess.run(
            [
                sys.executable,
                "examples/starter/new-site.py",
                root,
                "--domain",
                "example.com",
                "--alias",
                "example.net",
                *layout,
            ],
            check=True,
        )
        for path in root.rglob("*"):
            if path.is_file() and path.name != "AGENTS.md":
                assert not re.search(r"(?<!\$)\{\{", path.read_text("utf8")), path
        for file in ("deploy", "check-site"):
            assert "@v1" in (root / f".github/workflows/{file}.yml").read_text("utf8")
        lint(root)
        check = root / ".github/workflows/check-site.yml"
        check.write_bytes(
            check.read_bytes().replace(b"  # workflow_run:", b"  workflow_run:").replace(b"  #   ", b"    ")
        )
        lint(root)
