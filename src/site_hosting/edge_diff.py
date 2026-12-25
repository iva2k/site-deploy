"""Compare public edge files in one read-only SSH session."""

import difflib
import json
import re
import shlex
import subprocess
import sys

FILES = ("docker-compose.yml", "dynamic/routes.yml")
MANIFEST = ".site-hosting-env-keys"
READ = """
import json,sys
from pathlib import Path
root=Path(sys.argv[1]).expanduser()
files={}
for name in sys.argv[2:]:
    path=root/name
    if path.is_symlink() or path.parent.is_symlink():
        sys.exit("Refusing a symlink in the edge files")
    try:
        files[name]=path.read_text("utf-8")
    except FileNotFoundError:
        files[name]=None
print(json.dumps(files))
"""


def add_manifest(files):
    env = dict(files).get(".env")
    if env is not None:
        names = sorted(set(re.findall(rb"(?m)^[ \t]*([A-Za-z_]\w*)[ \t]*=", env)))
        files.append((MANIFEST, b"\n".join(names) + b"\n"))


def compare(command, directory, files):
    wanted = {key: value.decode() for key, value in files if key in (*FILES, MANIFEST)}
    remote = shlex.join(["python3", "-c", READ, directory, *wanted])
    try:
        response = subprocess.run([*command, remote], stdout=subprocess.PIPE, timeout=60, check=True)
        current = json.loads(response.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print("Cannot read edge files:", error, file=sys.stderr)
        return 2
    changed = False
    for path, data in wanted.items():
        old = current[path]
        if old == data:
            continue
        if path == MANIFEST:
            if old is None:
                print("No previous variable-name list. Current names:", ", ".join(data.splitlines()))
                continue
            before = set(old.splitlines())
            after = set(data.splitlines())
            for sign, names in (("+", after - before), ("-", before - after)):
                for name in sorted(names):
                    if re.fullmatch(r"[A-Za-z_]\w*", name):
                        print(sign, name)
                        changed = True
        else:
            changed = True
            for line in difflib.unified_diff(
                (old or "").splitlines(),
                data.splitlines(),
                fromfile="server/" + path if old is not None else "/dev/null",
                tofile="local/" + path,
                lineterm="",
            ):
                print(line)
    return int(changed)
