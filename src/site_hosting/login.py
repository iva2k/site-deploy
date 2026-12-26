"""Manage one OpenSSH Host block and verify login without saving passwords."""

import difflib
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

from .operations import confirm

ADD = r"""set -eu
umask 077
mkdir -p ~/.ssh
touch ~/.ssh/authorized_keys
chmod 700 ~/.ssh
chmod 600 ~/.ssh/authorized_keys
if ! awk -v blob="$2" '{for(i=2;i<=NF;i++) if($i==blob) found=1} END{exit !found}' ~/.ssh/authorized_keys; then
    printf '\n%s %s\n' "$1" "$2" >> ~/.ssh/authorized_keys
fi
"""


def block(text, name):
    begin = f"# site-hosting begin {name}"
    end = f"# site-hosting end {name}"
    managed = re.search(rf"(?ms)^{re.escape(begin)}\r?\n.*?^{re.escape(end)}(?:\r?\n|$)", text)
    if managed:
        return managed.span(), True
    if begin in text or end in text:
        raise ValueError("incomplete managed Host block")
    for match in re.finditer(r"(?im)^[ \t]*Host[ \t]+([^\r\n]+)", text):
        names = match[1].split("#")[0].split()
        if name not in names:
            continue
        if names != [name]:
            raise ValueError("split the shared Host block before changing it")
        following = re.compile(r"(?im)^[ \t]*(Host|Match|# site-hosting begin)[ \t]+").search(text, match.end())
        return (match.start(), following.start() if following else len(text)), False
    return (0, 0), False


def manage(args):
    if not re.fullmatch(r"[a-zA-Z0-9_][\w.-]*", args.name):
        raise ValueError("invalid SSH alias")
    cmd = ["ssh", "-o", "StrictHostKeyChecking=ask", "-o", "ConnectTimeout=12"]

    def test():
        return subprocess.run([*cmd, "-o", "BatchMode=yes", args.name, "hostname"]).returncode

    if args.action == "status":
        # Let OpenSSH resolve shared Host blocks, patterns and Include files.
        # Only init needs a block it can safely replace.
        cmd += ["-o", "UpdateHostKeys=no"]
        if args.host:
            if not re.fullmatch(r"[a-zA-Z0-9][\w.:-]*", args.host):
                raise ValueError("invalid HostName")
            cmd += ["-o", f"HostName={args.host}"]
        for flag, value in (("-p", args.port), ("-l", args.user), ("-i", args.identity)):
            if value is not None:
                cmd += [flag, str(value)]
        settings = subprocess.check_output([*cmd, "-G", args.name], text=True)
        for line in settings.splitlines():
            field, _, value = line.partition(" ")
            if field in ("hostname", "port", "user"):
                print(line)
            elif field == "identityfile":
                print(line, "(present)" if Path(value).expanduser().is_file() else "(missing)")
        return int(bool(test()))

    directory = Path.home() / ".ssh"
    config = directory / "config"
    text = config.read_bytes().decode() if config.exists() else ""
    (start, stop), managed = block(text, args.name)
    old = text[start:stop]

    def setting(field, default):
        found = re.search(rf"(?im)^[ \t]*{field}\s+(.+)$", old)
        return found[1].strip().strip('"') if found else default

    host = args.host or setting("HostName", args.name)
    port = int(args.port or setting("Port", 22))
    user = args.user or setting("User", os.getenv("USER") or os.getenv("USERNAME"))
    if (
        not re.fullmatch(r"[a-zA-Z0-9][\w.:-]*", host)
        or not 0 < port <= 65535
        or not re.fullmatch(r"[\w.-]+", user)
    ):
        raise ValueError("invalid HostName, Port or User")
    identity = args.identity or setting("IdentityFile", directory / ("id_ed25519_" + args.name))
    key = Path(identity).expanduser().resolve()
    if any(c in key.as_posix() for c in '"\r\n%'):
        raise ValueError("invalid IdentityFile")
    public = Path(str(key) + ".pub")
    new = f"""# site-hosting begin {args.name}
Host {args.name}
    HostName {host}
    User {user}
    Port {port}
    IdentityFile "{key.as_posix()}"
    IdentitiesOnly yes
# site-hosting end {args.name}
"""
    if old != new:
        print("".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), "current", "proposed")))
        confirm("Replace existing unmarked Host block?" if old and not managed else "Write SSH configuration?")
    directory.mkdir(mode=0o700, exist_ok=True)
    if not key.exists():
        if public.exists():
            raise ValueError("refusing to replace an existing public key")
        print("Choose a passphrase or press Enter. A coding agent cannot answer a passphrase prompt.", flush=True)
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-f", key], check=True)
    if old != new:
        if config.is_symlink():
            raise ValueError("refusing to replace a symlinked SSH config")
        if config.exists():
            shutil.copy2(config, config.with_name(f"config.bak-{time.time_ns()}"))
        tmp = config.with_name(f"config.new-{time.time_ns()}")
        with tmp.open("xb") as stream:
            tmp.chmod(0o600)
            stream.write((text[:start] + new + text[stop:]).encode())
        tmp.replace(config)
    if test() == 0:
        return 0
    print("Compare the fingerprint shown by ssh on the server console with:", flush=True)
    print("sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub", flush=True)
    # Only public material appears in the remote command.
    if public.exists():
        data = public.read_text()
    else:
        data = subprocess.check_output(["ssh-keygen", "-y", "-f", key], text=True)
    kind, blob, *_ = data.split()
    if not kind.startswith(("ssh-", "ecdsa-", "sk-")) or not re.fullmatch(r"[\w+/=]+", blob):
        raise ValueError("invalid public key")
    subprocess.run(
        [
            *cmd,
            "-o",
            "PreferredAuthentications=keyboard-interactive,password",
            args.name,
            shlex.join(["sh", "-c", ADD, "authorize", kind, blob]),
        ],
        check=True,
    )
    return int(bool(subprocess.run([*cmd, args.name, "hostname"]).returncode))
