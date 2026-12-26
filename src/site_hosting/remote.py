"""Run a server command in a single SSH session. Stdin belongs to the user."""

import base64
import re
import shlex
import subprocess
import sys

from . import version_label
from .sites import SSH_NAME

SCRIPT = r"""
set -eu
umask 077
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
trap 'exit 2' HUP INT TERM
printf %s "$1" | base64 -d > "$tmp/sites.yaml"
cli="$2/bin/site-hosting"
local_version=$3
shift 3
update="Review the release and run site-hosting edge deploy --server-only from your workstation."
if ! remote_version=$("$cli" --version) || ! "$cli" "$1" --help >/dev/null 2>&1; then
  echo "Server lacks $1. $update" >&2
  exit 2
fi
# An installed package knows no commit: then compare the versions alone.
a=$remote_version b=$local_version
case $a in *" "*) ;; *) b=${b%% *} ;; esac
case $b in *" "*) ;; *) a=${a%% *} ;; esac
if [ "$a" != "$b" ]; then
  echo "Server $remote_version, workstation $local_version. $update" >&2
fi
"$cli" "$@" --config "$tmp/sites.yaml"
"""


def remote(options, inventory):
    if not re.fullmatch(SSH_NAME, options.server):
        raise ValueError("invalid SSH name")
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not options.json
    flags = ["-t"] if interactive else ["-T", "-o", "BatchMode=yes"]
    args = [options.command, *getattr(options, "domains", [])]
    if getattr(options, "domain", None):
        args.append(options.domain)
    if getattr(options, "only", None):
        args += ["--only", options.only]
    if getattr(options, "server_notes", None):
        args += ["--server-notes", str(options.server_notes)]
    for name in ("shared", "public", "json"):
        if getattr(options, name, False):
            args.append("--" + name)
    data = base64.b64encode(inventory.raw.encode()).decode()
    script = SCRIPT if interactive else "export SITE_HOSTING_BATCH=1\n" + SCRIPT
    command = shlex.join(
        ["bash", "-c", script, "site-hosting", data, inventory.server["directory"], version_label(), *args]
    )
    result = subprocess.run(
        ["ssh", *flags, options.server, command], stdin=None if interactive else subprocess.DEVNULL
    )
    if result.returncode == 255:
        print("SSH connection failed", file=sys.stderr)
        return 2
    return result.returncode
