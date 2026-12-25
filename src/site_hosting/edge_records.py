from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from . import config_dir

LOCAL = config_dir()

# The servers this checkout has deployed: a deploy by name that succeeds is
# recorded here, with the options it ran with, and a bare deploy.py deploys
# them all again. A record holds no secret: names, options and the paths of
# the key, config and .env files, never their contents, and no password.
# It names your servers and paths, so it's gitignored.
SERVERS_FILE = LOCAL / "servers.json"
DEFAULT_REMOTE_DIR = "~/site-edge"

# ---- the servers this checkout deploys -------------------------------------


def load_servers(source: Path = SERVERS_FILE) -> list[dict]:
    """The records in SERVERS_FILE, oldest first; none when it doesn't exist."""
    if source == SERVERS_FILE and not source.exists():
        return []
    try:
        data = json.loads(sys.stdin.read() if str(source) == "-" else source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"Can't read {source}: {e}") from None
    servers = data.get("servers") if isinstance(data, dict) else None
    if not isinstance(servers, list) or not all(
        isinstance(s, dict)
        and isinstance(s.get("target"), str)
        and s["target"]
        and not s["target"].startswith("-")
        for s in servers
    ):
        raise SystemExit(f'{source} isn\'t a list of servers ({{"servers": [{{"target": ...}}, ...]}})')
    return servers


def save_servers(servers: list[dict]) -> None:
    """Write SERVERS_FILE, replacing it in one step."""
    LOCAL.mkdir(parents=True, exist_ok=True)
    tmp = SERVERS_FILE.with_name(SERVERS_FILE.name + ".tmp")
    tmp.write_text(json.dumps({"servers": servers}, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, SERVERS_FILE)


# Why a bare run skips a server recorded without a config (an interview
# deploy, or --reuse without one). It would have to deploy it with --reuse,
# which renders docker-compose.yml's cert resolvers from the config alone:
# without one, only the HTTP-01 resolver, so routes on a DNS-01 resolver
# lose their certificates. And a local .env would replace the remote one
# verbatim, dropping the ACME_EMAIL the interview wrote.
NO_CONFIG_HELP = (
    "For a bare run to deploy it, deploy it by name once with its edge's config"
    " (config.EXAMPLE.yaml shows the format):\n    python edge/deploy.py {target} --config <file>"
)


def describe_server(rec: dict) -> str:
    """One line: where a recorded server is and how a bare deploy.py deploys it."""
    target = rec["target"] + (f" -p {rec['port']}" if rec.get("port") else "")
    parts = [target, f"dir {rec.get('remote_dir') or DEFAULT_REMOTE_DIR}"]
    if rec.get("config"):
        parts.append(f"config {rec['config']}")
        if rec.get("reuse"):
            parts.append("--reuse")
    else:
        parts.append("no config, so a bare run skips it")
    if rec.get("no_server"):
        parts.append("--no-server")
    return "  ".join(parts)


def absolute(p: str | Path | None) -> str | None:
    """``p`` as an absolute path, for a record that works from any directory."""
    return str(Path(p).expanduser().resolve()) if p else None


def record_server(args: argparse.Namespace) -> None:
    """Add or update the record of a server just deployed by name.

    The fields are listed here, one by one, and none is a secret: the key,
    config and .env go in as paths, and passwords (SSH or sudo) never do.
    """
    servers = load_servers()
    old = next((s for s in servers if s["target"] == args.ssh_target), None)
    now = datetime.now().isoformat(timespec="seconds")
    rec = {
        "target": args.ssh_target,
        "port": args.port,
        "identity": absolute(args.identity),
        "remote_dir": args.remote_dir,
        "config": absolute(args.config),
        "env_file": absolute(args.env_file),
        "reuse": bool(args.reuse),
        "no_server": bool(args.no_server),
        "added": old.get("added", now) if old else now,
        "last_deploy": now,
    }
    if old:
        servers[servers.index(old)] = rec
    else:
        servers.append(rec)
    save_servers(servers)
    if not rec["config"]:
        print(
            f"\n  Recorded {args.ssh_target} in {SERVERS_FILE}, without a config, so a bare deploy.py skips it."
            f"\n  {NO_CONFIG_HELP.format(target=args.ssh_target)}"
        )
    elif not old:
        print(f"\n  Recorded {args.ssh_target} in {SERVERS_FILE}: a bare deploy.py deploys it again.")


def list_servers() -> int:
    """Print the recorded servers."""
    servers = load_servers()
    if not servers:
        print(f"No servers recorded in {SERVERS_FILE}. A deploy by name that succeeds records its server.")
        return 0
    print(f"Servers recorded in {SERVERS_FILE}:")
    for rec in servers:
        print(f"  {describe_server(rec)}  (last deploy {rec.get('last_deploy', '?')})")
    return 0


def forget_server(target: str) -> int:
    """Remove ``target``'s record."""
    servers = load_servers()
    kept = [s for s in servers if s["target"] != target]
    if len(kept) == len(servers):
        print(f"{target} isn't recorded in {SERVERS_FILE}.", file=sys.stderr)
        return 1
    save_servers(kept)
    print(f"Forgot {target}: a bare deploy.py no longer deploys it.")
    return 0
