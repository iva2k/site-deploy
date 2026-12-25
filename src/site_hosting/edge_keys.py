from __future__ import annotations

import getpass
import os
import socket
import subprocess
import sys
from pathlib import Path

from .edge_ssh import (
    DEFAULT_SSH_OPTS,
    SshTools,
    can_connect_without_password,
    find_app,
    repair_console_output,
    ssh_args,
    to_msys_path,
    verify_ssh_password,
)

# Append the public key on stdin to ~/.ssh/authorized_keys unless that exact line is there already.
ADD_KEY_COMMAND = (
    'umask 077 && mkdir -p ~/.ssh && f=~/.ssh/authorized_keys && touch "$f" && k=$(cat) && '
    'if grep -qxF -- "$k" "$f"; then echo "the key was already in $f"; '
    'else { [ ! -s "$f" ] || [ -z "$(tail -c1 "$f")" ] || echo; printf "%s\\n" "$k"; } >> "$f" '
    '&& echo "key added to $f"; fi'
)


def key_has_passphrase(keygen: str, key: Path) -> bool:
    """True if ``key`` can't be read with an empty passphrase."""
    result = subprocess.run(
        [keygen, "-y", "-P", "", "-f", to_msys_path(str(key))],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )
    return result.returncode != 0


def setup_key_login(
    tools: SshTools, ssh_target: str, identity: str | None, port: int | None
) -> tuple[str, str | None] | None:
    """Make key login to ``ssh_target`` work: the first step for a server from zero.

    The key is ``identity``, or ``~/.ssh/id_ed25519``; ssh-keygen makes it when
    it doesn't exist. Its public half goes into the server's
    ``~/.ssh/authorized_keys`` over one password login. Returns the key's path
    and, when sshpass took the password, the password (sudo's, most likely);
    None when key login still doesn't work.
    """
    key = Path(identity).expanduser() if identity else Path.home() / ".ssh" / "id_ed25519"
    # A key in Python's home that ssh doesn't look at by itself (an MSYS2 ssh
    # can have another home) may already be authorized.
    if key.exists() and can_connect_without_password(tools.ssh, ssh_target, str(key), port):
        print(f"  Key login works with {key}.\n")
        return str(key), None
    keygen = find_app("ssh-keygen", Path(tools.ssh).parent)
    if not keygen:
        print("  ssh-keygen not found next to ssh: make a key with it and pass it with -i.", file=sys.stderr)
        return None
    if not key.exists():
        key.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        print(f"  Making a new key, {key}. ssh-keygen asks for a passphrase: Enter for none.")
        comment = f"{getpass.getuser()}@{socket.gethostname()} site-hosting"
        made = subprocess.run([keygen, "-t", "ed25519", "-f", to_msys_path(str(key)), "-C", comment], check=False)
        repair_console_output()
        if made.returncode != 0 or not key.exists():
            print("  ssh-keygen failed.", file=sys.stderr)
            return None
    pub_path = Path(f"{key}.pub")
    if not pub_path.exists():
        print(f"  {pub_path} is missing. Write it with: ssh-keygen -y -f {key} > {pub_path}", file=sys.stderr)
        return None
    pub = pub_path.read_text(encoding="utf-8").strip()

    print(f"  Adding {pub_path.name} to ~/.ssh/authorized_keys on {ssh_target}, over one password login.")
    opts = [*DEFAULT_SSH_OPTS, "-o", "PubkeyAuthentication=no", *ssh_args(None, port)]
    prefix: list[str] = []
    password: str | None = None
    pwd_file: str | None = None
    if tools.sshpass:
        verified = verify_ssh_password(tools.sshpass, tools.ssh, ssh_target, opts)
        if verified is None:
            return None
        password, pwd_file = verified
        prefix = [tools.sshpass, "-f", to_msys_path(pwd_file)]
    try:
        # ssh reads a password from the terminal, not from stdin, which
        # carries the key; its errors go straight to the console.
        added = subprocess.run(
            [*prefix, tools.ssh, *opts, ssh_target, ADD_KEY_COMMAND],
            input=(pub + "\n").encode("utf-8"),
            stdout=subprocess.PIPE,
            check=False,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        print("  The server didn't answer in time.", file=sys.stderr)
        return None
    finally:
        repair_console_output()
        if pwd_file is not None:
            try:
                os.unlink(pwd_file)
            except OSError:
                pass
    if added.returncode != 0:
        print(
            f"  Adding the key failed (ssh exit {added.returncode}). If the server takes no passwords,\n"
            "  add this line to ~/.ssh/authorized_keys there some other way, then run this again:\n"
            f"    {pub}",
            file=sys.stderr,
        )
        return None
    print(f"  {added.stdout.decode('utf-8', errors='replace').strip()}")
    if can_connect_without_password(tools.ssh, ssh_target, str(key), port):
        print("  Key login works.\n")
        return str(key), password
    if key_has_passphrase(keygen, key):
        print(
            f"  The key has a passphrase: add it to your agent (ssh-add {key}), then run this again.",
            file=sys.stderr,
        )
    else:
        print(
            "  The server still refuses the key. Check sshd's PubkeyAuthentication and AllowUsers there,\n"
            "  and that only you can write your home directory and ~/.ssh.",
            file=sys.stderr,
        )
    return None
