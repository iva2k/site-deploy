"""Set up a site-hosting server over SSH and deploy its edge (Traefik).

From a fresh Debian or Ubuntu server, a plain ``deploy.py user@host`` does
every step but one: Docker and its compose plugin, which you install first
(edge/README.md, "Prerequisites"). Without them the edge deploy stops at
"docker missing" and prints DOCKER_INSTALL_HELP below. It logs in as a user
who can sudo, or as root. The steps:

  1. Key login: when it doesn't work yet, makes ``~/.ssh/id_ed25519`` (or
     the ``-i`` key) if missing and adds it to the server's authorized_keys
     over one password login.
  2. The server step (skip with ``--no-server``): packages, Apache's modules
     and its port behind the edge (127.0.0.1:880, or the port of the edge
     config's apache.url), and this repo in
     /opt/site-hosting, cloned, or updated after you have read the incoming
     diff. It shows what it would change and asks first; a server that is set
     up needs nothing and asks nothing.
  3. The edge (skip with ``--server-only``), as below.

Interviews the operator for site-specific values (ACME email, public
hostnames, LAN target URLs), assembles the edge/ files in memory,
and pushes them to the server inside a single ssh+bash session that
also runs ``docker compose up -d`` and post-launch checks. One auth
attempt for the whole deploy keeps fail2ban / sshguard happy on
aggressive servers.

Tooling discovery: the script needs only ``ssh`` (and optionally
``sshpass`` for one-prompt password auth). On Windows, MSYS2 / Cygwin /
Git-Bash all ship ``rsync`` alongside their own ssh, so finding "ssh
next to rsync" reliably picks the toolchain-correct ssh instead of
whatever's first on PATH (which on Windows is often the broken native
OpenSSH). ``rsync`` itself isn't used for file transfer - files are
base64-encoded into the bash script and decoded on the remote.

SSH connection multiplexing: a master connection is opened up front
(``ssh -M -f -N``, one password / 2FA prompt), verified with
``ssh -O check``, then reused for follow-up commands (the optional log
tail). The master is torn down on exit. On Windows, direct slave
attach is unreliable, so the deploy bundles all remote work into one
ssh call regardless. For zero prompts on any platform, use ssh-agent +
public-key auth.

Usage:
    python deploy.py user@edge-host                    # recorded in servers.json once it succeeds
    python deploy.py                                   # every server recorded with a config, with its options
    python deploy.py --list                            # the recorded servers
    python deploy.py user@edge-host --forget           # stop deploying it with a bare deploy.py
    python deploy.py user@edge-host --server-only      # key login and the server step, no edge
    python deploy.py user@edge-host --no-server        # the edge alone
    python deploy.py user@edge-host --remote-dir '~/site-edge' --no-up  # quote ~ for the server
    python deploy.py edge-host -i ~/.ssh/id_ed25519 -p 2222
    python deploy.py edge-host --reuse                 # keep remote .env / routes.yml
    python deploy.py edge-host --logs                  # follow Traefik's log after the deploy
    python deploy.py edge-host --no-multiplex          # one prompt per command
    python deploy.py edge-host --config ../other/config.yaml --env-file /tmp/edge.env
    python deploy.py edge-host --config config.yaml --render-only out/   # write files locally, no SSH
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import edge_diff, resource
from .edge_interview import ask_yes, confirm, interview
from .edge_keys import setup_key_login
from .edge_records import (
    DEFAULT_REMOTE_DIR,
    LOCAL,
    NO_CONFIG_HELP,
    SERVERS_FILE,
    absolute,
    describe_server,
    forget_server,
    list_servers,
    load_servers,
    record_server,
    save_servers,
)
from .edge_render import (
    collect_resolvers,
    config_get,
    effective_tls_for_entry,
    load_config,
    normalize_apache_domains_config,
    render_compose,
)
from .edge_server import SITE_HOSTING_DIR, apache_listen, server_step
from .edge_ssh import (
    DEFAULT_SSH_OPTS,
    WIN_DIRECT_SLAVE_UNRELIABLE,
    SshTools,
    can_connect_without_password,
    close_ssh_master,
    find_tools,
    make_master_socket_path,
    open_ssh_master,
    repair_console_output,
    run_streaming_ssh,
    ssh_args,
    ssh_command_hint,
    ssh_supports_multiplex,
    to_msys_path,
    verify_ssh_password,
)
from .edge_upload import build_unified_deploy_script

HERE = resource("edge")
DESCRIPTION = (__doc__ or "Deploy the LAN edge Traefik stack.").splitlines()[0]

DOCKER_INSTALL_HELP = """\
Docker or the docker compose plugin is missing on the remote host.

Recommended: Docker's install script. It adds Docker's official apt/dnf repo
and installs the engine + CLI + containerd + compose plugin + buildx in one
shot, on the distros it supports: Debian, Ubuntu, Raspberry Pi OS, Fedora,
and RHEL and its rebuilds (CentOS, Rocky, Alma, Oracle). Not Arch.

    curl -fsSL https://get.docker.com | sh
    sudo usermod -aG docker $USER    # log out / back in for the group change to apply
    sudo systemctl enable --now docker

Distro packages (no third-party repo, but the compose package's name varies):

    Ubuntu 22.04+:
        sudo apt-get install -y docker.io docker-compose-v2
    Debian 13+:
        sudo apt-get install -y docker.io docker-cli docker-compose
    Debian 12: use the script above. Its docker-compose is the old v1,
        which 'docker compose' doesn't find, and it has no docker-compose-v2.
    Fedora 39+:
        sudo dnf install -y moby-engine docker-compose
    Arch:
        sudo pacman -S docker docker-compose

If 'apt' reports 'Unable to locate package docker-compose-plugin', it means
that package lives only in Docker's official repository (download.docker.com)
- not in your distro's repos. Either:
  (a) use the get.docker.com script above (simplest), or
  (b) install your distro's package above: docker-compose-v2 on Ubuntu 22.04+,
      docker-compose on Debian 13+ (none on Debian 12), or
  (c) follow the manual repo steps at https://docs.docker.com/engine/install/

Reference: https://docs.docker.com/engine/install/
"""

PORT_CONFLICT_HELP = """\
  If an edge (Traefik) already runs from another directory, such as an
  install made before the default --remote-dir changed, deploy to that
  directory: pass it with --remote-dir, as the lines above show, rather
  than start a second edge beside it.

  Otherwise free :80 and :443 before re-running. Without sudo, listener
  process names may show as 'unknown' / 'probable'; for full detail run
  on the remote:

      sudo ss -tlnp 'sport = :80 or sport = :443'
"""

DOCKER_ACCESS_HELP = """\
  Docker is installed on the remote, but the SSH user cannot access the
  daemon socket /var/run/docker.sock.

  Most common cause: the user is not in the 'docker' group. Fix on the
  remote host:

      sudo usermod -aG docker $USER
      # then log out and reconnect (or run 'newgrp docker' in the current
      # shell) so the new group membership takes effect.

  Verify:

      ssh <user>@<host> docker ps    # should succeed without sudo

  If 'docker info' instead reports 'Cannot connect to the Docker daemon',
  the service is stopped - start it with:

      sudo systemctl enable --now docker
"""


def deploy_all(args: argparse.Namespace) -> int:
    """Deploy every recorded server in turn, each with its recorded options.

    Flags given with the bare command (--no-server, --reuse, --recreate,
    --server-only ...) apply to every server. A server recorded without a
    config is skipped (NO_CONFIG_HELP says why), so the interview never runs
    here. The live log tail is skipped, and a server that fails doesn't stop
    the others.
    """
    servers = args.records if args.records is not None else load_servers()
    if not servers:
        print(
            f"No servers recorded in {SERVERS_FILE} yet. Deploy one by name first:\n"
            "  python edge/deploy.py user@host\n"
            "A deploy that succeeds records its server, and a bare deploy.py deploys them all.",
            file=sys.stderr,
        )
        return 2
    print(f"\nServers in {SERVERS_FILE}:")
    for i, rec in enumerate(servers, 1):
        print(f"  {i}. {describe_server(rec)}")
    n = sum(1 for rec in servers if rec.get("config"))
    if n == 0:
        print(
            "\nNone of them has a config, so a bare run deploys none. Deploy each by name once with its"
            " edge's config\n(config.EXAMPLE.yaml shows the format):\n  python edge/deploy.py user@host --config <file>",
            file=sys.stderr,
        )
        return 1
    if n == len(servers):
        which = "it" if n == 1 else f"all {n}"
    else:
        which = "the one with a config" if n == 1 else f"the {n} with a config"
    if not ask_yes(f"\nDeploy to {which}?", default=False):
        print("Nothing deployed.")
        return 1

    results: list[tuple[str, str]] = []
    for i, rec in enumerate(servers, 1):
        target = rec["target"]
        print(f"\n{'=' * 72}\n[{i}/{len(servers)}] {target}\n{'=' * 72}")
        if not rec.get("config"):
            print(f"  Skipped: recorded without a config.\n  {NO_CONFIG_HELP.format(target=target)}")
            results.append((target, "skipped: no config"))
            continue
        missing = [
            p for p in (rec.get("identity"), rec.get("config"), rec.get("env_file")) if p and not Path(p).exists()
        ]
        if missing:
            print(f"  Skipped: {', '.join(missing)} no longer exists. Deploy it by name to record new paths.")
            results.append((target, "skipped: " + ", ".join(missing) + " missing"))
            continue
        one = argparse.Namespace(**vars(args))
        one.ssh_target = target
        one.port = rec.get("port")
        one.identity = rec.get("identity")
        one.remote_dir = rec.get("remote_dir") or DEFAULT_REMOTE_DIR
        one.config = Path(rec["config"])
        one.env_file = Path(rec["env_file"]) if rec.get("env_file") else None
        one.reuse = args.reuse or bool(rec.get("reuse"))
        one.no_server = args.no_server or bool(rec.get("no_server"))
        one.logs = False
        try:
            rc = deploy_one(one)
        except SystemExit as e:
            if e.code not in (None, 0) and not isinstance(e.code, int):
                print(e.code, file=sys.stderr)
            rc = e.code if isinstance(e.code, int) else 1
        if rc == 0 and not one.server_only and not args.no_record:
            # Key login may have been set up just now, with a new key.
            rec.update(identity=absolute(one.identity), last_deploy=datetime.now().isoformat(timespec="seconds"))
            save_servers(servers)
        results.append((target, "ok" if rc == 0 else f"FAILED (exit {rc})"))

    print(f"\n{'=' * 72}\n{len(servers)} server(s):")
    for target, outcome in results:
        print(f"  {target}: {outcome}")
    return 0 if all(outcome == "ok" for _, outcome in results) else 1


def main(diff_only: bool = False) -> int:
    """Entry point: parse args, discover tools, set up multiplex master, deploy."""
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument(
        "ssh_target",
        nargs="?",
        help="SSH destination, e.g. user@edge-host or host alias from ~/.ssh/config. "
        f"Leave it out to deploy every server recorded in {SERVERS_FILE.name} with a config",
    )
    parser.add_argument(
        "--remote-dir",
        help=f"remote directory, relative to the remote home or with a quoted ~ (default: {DEFAULT_REMOTE_DIR})",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help=f"list the servers recorded in {SERVERS_FILE.name}, which a bare deploy.py deploys, and stop",
    )
    parser.add_argument(
        "--forget",
        action="store_true",
        help=f"remove the target from {SERVERS_FILE.name}, so a bare deploy.py no longer deploys it, and stop",
    )
    parser.add_argument("-i", "--identity", help="SSH private key file")
    parser.add_argument("-p", "--port", type=int, help="SSH port")
    parser.add_argument(
        "--reuse",
        action="store_true",
        help="skip interview; keep the remote .env and dynamic/routes.yml as-is. "
        "Only docker-compose.yml and README.md are pushed.",
    )
    parser.add_argument(
        "--no-server",
        action="store_true",
        help=f"skip the server step (packages, Apache's modules and port, {SITE_HOSTING_DIR}); deploy the edge alone",
    )
    parser.add_argument(
        "--server-only",
        action="store_true",
        help="set up key login and run the server step, then stop: no edge deploy",
    )
    parser.add_argument("--no-up", action="store_true", help="skip 'docker compose up -d' on the remote")
    parser.add_argument(
        "--logs",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="after the bring-up, follow Traefik's log until Ctrl-C (default: --no-logs, return once the deploy is done). "
        "A run over every recorded server never follows it",
    )
    parser.add_argument(
        "--no-multiplex",
        action="store_true",
        help="disable SSH connection multiplexing (one password / 2FA prompt per command)",
    )
    parser.add_argument(
        "--force-multiplex",
        action="store_true",
        help="force SSH multiplexing even on platforms where it is auto-disabled (Windows native OpenSSH)",
    )
    parser.add_argument(
        "--no-sudo",
        action="store_true",
        help="don't try sudo on the remote (less detail in port-conflict diagnostics). "
        "Default: feeds the SSH password to 'sudo -S' on the remote when available, "
        "or falls back to 'sudo -n' for passwordless sudo configurations.",
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="pass --force-recreate to 'docker compose up -d' so the traefik "
        "container is rebuilt even if its compose config hasn't changed. Use when "
        "an already-running container is in a stuck / restarting / exited state - "
        "plain 'up -d' would leave it alone.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to a deploy config file (.toml / .json / .yaml) that supplies "
        "interview answers non-interactively. Errors if the path doesn't exist. "
        "If omitted, auto-detects config.{yaml,yml,toml,json} next to deploy.py. "
        "Schema documented in the README 'TLS / Let's Encrypt' section. Any "
        "field missing from the config still falls back to the interactive prompt.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Local .env whose variables (DNS provider credentials and other secrets) are "
        "merged into the pushed .env. Default: .env next to deploy.py. Lets the instance "
        "keep its secrets outside this repo.",
    )
    parser.add_argument(
        "--render-only",
        type=Path,
        default=None,
        metavar="DIR",
        help="Render docker-compose.yml and dynamic/routes.yml into DIR and stop: no SSH, "
        "nothing pushed. The .env is not written. Use it to diff a deploy against the server.",
    )
    parser.add_argument(
        "--server-ref", help="server release tag, branch or full commit (default: package release)"
    )
    parser.add_argument("--sites", help="replace apache.domains from a site inventory (or -)")
    parser.add_argument("--servers", type=Path, help="read caller-supplied server records from JSON or -")
    parser.add_argument("--no-record", action="store_true", help="do not write servers.json")
    args = parser.parse_args()
    args.records = None
    if args.servers:
        if args.forget or args.sites:
            parser.error("--servers excludes --sites and --forget")
        args.no_record = True
        args.records = load_servers(args.servers)
        for record in args.records:
            for key in ("identity", "port", "remote_dir", "config", "env_file"):
                value = getattr(args, key)
                if value is not None:
                    record[key] = str(value) if isinstance(value, Path) else value
        if args.list:
            for record in args.records:
                print(describe_server(record))
            return 0
        if args.ssh_target:
            match = next((rec for rec in args.records if rec["target"] == args.ssh_target), None)
            if not match:
                parser.error("target not in caller's server records")
            args.identity = match.get("identity")
            args.port = match.get("port")
            args.remote_dir = match.get("remote_dir")
            args.config = Path(match["config"]) if match.get("config") else None
            args.env_file = Path(match["env_file"]) if match.get("env_file") else None
            args.reuse = args.reuse or bool(match.get("reuse"))
            args.no_server = args.no_server or bool(match.get("no_server"))
    if args.no_record and args.forget:
        parser.error("--no-record excludes --forget")
    args.diff_only = diff_only
    if args.server_ref and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]*", args.server_ref):
        parser.error("invalid server ref")
    if diff_only and (args.list or args.forget or args.server_only or args.render_only):
        parser.error("diff takes only a server and rendering options")
    if args.sites:
        from site_hosting.sites import load

        args.inventory = load(args.sites)
        args.ssh_target = args.ssh_target or args.inventory.server["ssh"]
        args.remote_dir = args.remote_dir or args.inventory.server["edge_dir"]
    if args.env_file is not None and not args.env_file.exists():
        parser.error(f"--env-file {args.env_file} does not exist")
    if args.server_only and (args.no_server or args.render_only is not None):
        parser.error("--server-only does not go with --no-server or --render-only")

    if diff_only and not args.ssh_target:
        parser.error("diff requires an SSH target or --sites")
    if args.ssh_target and args.ssh_target.startswith("-"):
        parser.error("invalid SSH target")
    if args.list:
        return list_servers()
    if args.ssh_target is None:
        if args.forget or args.render_only is not None:
            parser.error("--forget and --render-only need a target")
        per_server = [
            flag
            for flag, value in (
                ("-i", args.identity),
                ("-p", args.port),
                ("--remote-dir", args.remote_dir),
                ("--config", args.config),
                ("--env-file", args.env_file),
            )
            if value is not None
        ]
        if per_server and args.records is None:
            parser.error(
                f"{', '.join(per_server)}: each server keeps its own in {SERVERS_FILE.name}; "
                "to change one, deploy that server by name with the new value"
            )
        return deploy_all(args)
    if args.forget:
        return forget_server(args.ssh_target)
    if args.remote_dir is None:
        args.remote_dir = DEFAULT_REMOTE_DIR
    try:
        rc = deploy_one(args)
    except SystemExit as error:
        if not diff_only or error.code == 0:
            raise
        print(error, file=sys.stderr)
        return 2
    if (
        rc == 0
        and not diff_only
        and args.render_only is None
        and not args.server_only
        and not args.sites
        and not args.no_record
    ):
        record_server(args)
    return rc


def deploy_one(args: argparse.Namespace) -> int:
    """Deploy one server: key login, the server step, then the edge."""
    if args.render_only is not None:
        print(f"\nRendering edge files into {args.render_only} (no SSH)\n")
    else:
        action = "Comparing edge" if args.diff_only else "Deploying edge"
        print(f"\n{action} -> {args.ssh_target}:{args.remote_dir}\n")

    # Config resolution: explicit --config wins (and errors on missing); else
    # auto-detect config.{yaml,yml,toml,json} next to this script. The names
    # are .gitignored, so a present file means "use me" - picking it up
    # silently would be too magical, so we print a banner. A bare run deploys
    # only servers recorded with a config, so it never auto-detects one.
    config: dict = {}
    config_path: Path | None = args.config
    if config_path is None:
        for name in ("config.yaml", "config.yml", "config.toml", "config.json"):
            candidate = LOCAL / name
            if candidate.exists():
                config_path = candidate
                print(f"  Auto-detected config: {candidate} (override with --config or delete to disable)")
                break
    if config_path is not None:
        config = load_config(config_path) or {}
        if args.config is not None:
            print(f"  Loaded config: {config_path}")
        print()
    # Recorded with the server, so a bare deploy.py uses the same config.
    args.config = config_path
    # The server step's Apache Listen: the port the edge config sends Apache.
    if getattr(args, "inventory", None):
        config.setdefault("apache", {})["domains"] = [d.edge() for d in args.inventory.domains.values()]
    args.apache_listen = apache_listen(config)

    if args.render_only is not None:
        return _deploy(args, None, [], [], sudo_password=None, config=config)

    if args.diff_only:
        return _deploy(
            args,
            find_tools(),
            [],
            ["-o", "BatchMode=yes", *ssh_args(args.identity, args.port)],
            sudo_password=None,
            config=config,
        )
    tools = find_tools()
    print("  Discovered toolchain:")
    print(f"    ssh:     {tools.ssh}")
    print(f"    sshpass: {tools.sshpass or '(not found)'}")
    print()

    # Probe whether key / agent auth works. If it does, no prompts at all.
    # If not, prefer sshpass (one prompt total, password fed to every ssh /
    # scp / rsync invocation), falling back to ssh-multiplex (one prompt
    # for the master, then re-prompts on Windows MSYS2 since the slave
    # attach there is broken - see WIN_DIRECT_SLAVE_UNRELIABLE).
    print("  Probing SSH authentication mode (≤15s)…")
    needs_password = not can_connect_without_password(tools.ssh, args.ssh_target, args.identity, args.port)

    ssh_prefix: list[str] = []
    password_file: str | None = None
    sudo_password: str | None = None
    use_master = False

    # Key login first: every later step, and every later run, then needs no
    # SSH password. Declining keeps the password paths below.
    if needs_password and ask_yes(
        f"  Key login to {args.ssh_target} doesn't work yet. Set it up now?", default=True
    ):
        key_login = setup_key_login(tools, args.ssh_target, args.identity, args.port)
        if key_login is None:
            return 1
        args.identity, sudo_password = key_login
        needs_password = False

    if not needs_password:
        print("  Key / agent auth works - no password prompts expected.\n")
    elif tools.sshpass:
        print(f"  Password auth needed for {args.ssh_target}; sshpass available.")
        print("  Enter the password ONCE; it'll be auto-fed to every ssh / scp / rsync call.")
        # Verify the password with a test ssh before committing to the full
        # deploy; on sshpass exit 5 (rejected) the helper re-prompts, up to
        # 3 attempts. Saves users from wading through a half-broken deploy
        # caused by a typo'd password.
        verify_sshopts = DEFAULT_SSH_OPTS + ssh_args(args.identity, args.port)
        result = verify_ssh_password(tools.sshpass, tools.ssh, args.ssh_target, verify_sshopts)
        if result is None:
            return 1
        sudo_password, password_file = result
        # password_file stays in native form for the os.unlink() at exit;
        # the path inside the ssh_prefix arg list goes through to_msys_path
        # so MSYS sshpass gets a path it parses cleanly (and so the same
        # ssh_prefix is safe to splice into rsync's `-e` shell argument).
        ssh_prefix = [tools.sshpass, "-f", to_msys_path(password_file)]
        # Keep the password in scope so the remote pre-flight can pipe it
        # to `sudo -S` (matches upload.sh's "we already have the password,
        # feed it" pattern) for definitive port-listener detection without
        # re-prompting. Released when main() returns.
    else:
        print(
            "  Password auth needed but sshpass is not installed. Falling back to\n"
            "  the ssh multiplex master - one prompt for the master, but on Windows\n"
            "  MSYS2 each direct ssh exec will still re-prompt due to the AF_UNIX\n"
            "  slave-attach bug.\n"
            "\n"
            "  For a single-prompt deploy, install sshpass on this machine:\n"
            "    MSYS2 / Git Bash:  pacman -S sshpass\n"
            "    Debian / Ubuntu:   sudo apt-get install sshpass\n"
            "    macOS / Homebrew:  brew install hudochenkov/sshpass/sshpass\n"
            "\n"
            "  Or set up key auth:  ssh-copy-id " + args.ssh_target + "\n",
            file=sys.stderr,
        )
        use_master = not args.no_multiplex
        if use_master and not args.force_multiplex and not ssh_supports_multiplex(tools.ssh):
            print(
                "  Note: local ssh is Windows native OpenSSH; multiplex disabled too.\n"
                "        Use --force-multiplex to override, or run from Git Bash / WSL.\n"
            )
            use_master = False

    mux_socket: str | None = None
    if use_master:
        mux_socket = make_master_socket_path(args.ssh_target, args.port)
        if open_ssh_master(tools.ssh, args.ssh_target, args.identity, args.port, mux_socket):
            print("  SSH master established.\n")
        else:
            print("  SSH master setup failed; falling back to per-command authentication.\n", file=sys.stderr)
            try:
                Path(mux_socket).unlink(missing_ok=True)
            except OSError:
                pass
            mux_socket = None

    # Direct ssh / scp slave commands: only attach to master where it
    # actually helps. With sshpass, master is unnecessary (sshpass already
    # eliminates prompts). On Windows MSYS2 the slave attach is broken
    # for direct exec even when there's a master.
    # mux_socket is kept in native (Windows) form for Python file ops
    # like Path(...).unlink(); convert to MSYS form on the way out to
    # ssh, which on MSYS prefers the /c/... layout for socket paths.
    direct_mux_opts: list[str] = []
    if mux_socket and not WIN_DIRECT_SLAVE_UNRELIABLE:
        direct_mux_opts = ["-o", f"ControlPath={to_msys_path(mux_socket)}"]

    sshopts = DEFAULT_SSH_OPTS + direct_mux_opts + ssh_args(args.identity, args.port)

    try:
        if not args.no_server:
            rc, sudo_password = server_step(args, tools, ssh_prefix, sshopts, sudo_password)
            if rc != 0:
                return rc
        if args.server_only:
            return 0
        return _deploy(
            args,
            tools,
            ssh_prefix,
            sshopts,
            sudo_password=sudo_password,
            config=config,
        )
    finally:
        if mux_socket is not None:
            close_ssh_master(tools.ssh, args.ssh_target, mux_socket)
            try:
                Path(mux_socket).unlink(missing_ok=True)
            except OSError:
                pass
        if password_file is not None:
            try:
                os.unlink(password_file)
            except OSError:
                pass


def _deploy(
    args: argparse.Namespace,
    tools: SshTools | None,
    ssh_prefix: list[str],
    sshopts: list[str],
    *,
    sudo_password: str | None,
    config: dict,
) -> int:
    """Run the deploy flow: interview locally, then one ssh session does it all.

    The whole remote-side work (pre-flight + backup + file uploads via base64
    heredocs + ``docker compose up -d`` + post-launch checks) goes through
    ONE ``ssh user@host bash -s`` invocation. That's a single auth attempt
    no matter how many remote commands the deploy actually runs, which keeps
    fail2ban / sshguard happy on aggressive servers. The optional log tail
    at the end is a separate ssh (since it's interactive) - adds at most
    one more auth.
    """
    env_text: str | None = None
    routes_text: str | None = None
    # all_resolvers is populated by render_routes() in the non-reuse path;
    # the --reuse path uses reuse_resolvers locally and never reads this.
    # Pre-initialise so type checkers don't flag the unconditional read
    # path with --reuse-vs-not branching.
    all_resolvers: dict[str, tuple[str, str | None]] = {}

    if args.reuse:
        print("--reuse: skipping interview; remote .env and routes.yml will be preserved.")
    else:
        env_text, routes_text, all_resolvers = interview(args, config)

    # Assemble the file payload in memory. No staging dir / no rsync /
    # no scp - the unified bash script base64-decodes each file directly
    # into place on the remote, all inside the single ssh session.
    #
    # docker-compose.yml is rendered through render_compose() so the ACME
    # challenge marker becomes one resolver block per distinct
    # (tls_mode, dns_provider) tuple referenced by any router. With
    # --reuse we reconstruct the resolver set from the on-disk config
    # alone (the interview is skipped, so per-domain overrides come
    # straight from config.apache.domains[].tls_mode/dns_provider).
    if args.reuse:
        reuse_tls_mode = (
            str(config_get(config, "acme.tls_mode") or config_get(config, "tls_mode") or "http-01").strip().lower()
        )
        reuse_dns_provider_raw = config_get(config, "acme.dns_provider") or config_get(config, "dns_provider")
        reuse_dns_provider = str(reuse_dns_provider_raw).strip() if reuse_dns_provider_raw else None
        # Walk apache.domains to capture per-entry overrides; dev1/prod1
        # fall back to the global default. Empty config = single default
        # resolver.
        specs: list[tuple[str, str | None]] = [(reuse_tls_mode, reuse_dns_provider)]
        for entry in normalize_apache_domains_config(config_get(config, "apache.domains")):
            specs.append(effective_tls_for_entry(entry, reuse_tls_mode, reuse_dns_provider))
        reuse_resolvers = collect_resolvers(specs)
        compose_text = render_compose(
            (HERE / "docker-compose.yml").read_text(encoding="utf-8"),
            resolvers=reuse_resolvers,
        )
    else:
        compose_text = render_compose(
            (HERE / "docker-compose.yml").read_text(encoding="utf-8"),
            resolvers=all_resolvers,
        )

    files: list[tuple[str, bytes]] = [
        ("docker-compose.yml", compose_text.encode("utf-8")),
        ("README.md", (HERE / "README.md").read_bytes()),
    ]
    if not args.reuse:
        assert env_text is not None and routes_text is not None
        files += [
            (".env", env_text.encode("utf-8")),
            ("dynamic/routes.yml", routes_text.encode("utf-8")),
        ]
    else:
        # --reuse skips the interview, but if the user keeps secrets in
        # the local edge/.env we still want to push it so updates to
        # DNS provider tokens etc. land on the remote without manual scp.
        # No interview = no rendered ACME_EMAIL header, so push the local
        # file verbatim. If there's no local .env we leave the remote
        # alone (current --reuse behavior).
        reuse_local_env = args.env_file or LOCAL / ".env"
        if reuse_local_env.exists():
            print(f"  --reuse: pushing local {reuse_local_env.name} verbatim to refresh remote secrets")
            files.append((".env", reuse_local_env.read_bytes()))

    if args.render_only is not None:
        out = args.render_only
        for rel, data in files:
            if rel in (".env", "README.md"):
                continue
            target = out / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            print(f"  wrote {target}")
        return 0

    assert tools is not None, "SSH tools are discovered for every run that pushes"
    edge_diff.add_manifest(files)
    result = edge_diff.compare([*ssh_prefix, tools.ssh, *sshopts, args.ssh_target], args.remote_dir, files)
    if args.diff_only or result == 2:
        return result
    if not config and not args.reuse and not confirm(f"Push to {args.ssh_target}:{args.remote_dir} ?"):
        print("Aborted.")
        return 1
    script = build_unified_deploy_script(
        remote_dir=args.remote_dir,
        sudo_password=sudo_password,
        use_sudo=not args.no_sudo,
        files=files,
        do_backup=True,
        do_recreate=args.recreate,
        no_up=args.no_up,
    )

    print("\nRunning unified deploy (single ssh session)...\n")
    rc = run_streaming_ssh(
        [*ssh_prefix, tools.ssh, *sshopts, args.ssh_target, "bash", "-s"],
        script,
    )

    if rc == 10:
        print("\n  docker missing on remote.", file=sys.stderr)
        print(DOCKER_INSTALL_HELP, file=sys.stderr)
        return 1
    if rc == 11:
        print("\n  docker compose plugin missing on remote.", file=sys.stderr)
        print(DOCKER_INSTALL_HELP, file=sys.stderr)
        return 1
    if rc == 12:
        print("\n  docker daemon socket not accessible by this user.", file=sys.stderr)
        print(DOCKER_ACCESS_HELP, file=sys.stderr)
        return 1
    if rc == 13:
        print(file=sys.stderr)
        print(PORT_CONFLICT_HELP, file=sys.stderr)
        # The streamed output above already names what holds each port and,
        # when another edge runs, its directory.
        return 1
    if rc == 20:
        print(
            "\n  A remote file could not be backed up, so nothing was pushed.\n"
            f"  Check free space and permissions in {args.remote_dir} on the remote.",
            file=sys.stderr,
        )
        return 1
    if rc == 21:
        print(
            f"\n  The remote directory {args.remote_dir} could not be created or entered, so nothing was pushed.\n"
            "  Check the path and its permissions. A leading ~ must reach the server unexpanded:\n"
            "  quote it (--remote-dir '~/dir'), or give a path relative to the remote home (--remote-dir dir).",
            file=sys.stderr,
        )
        return 1
    if rc == 31:
        print(
            "\n  Traefik service was not found after 'docker compose up -d'.\n"
            f"  Try: {ssh_command_hint(args)} 'cd {args.remote_dir} && docker compose down && docker compose up -d'",
            file=sys.stderr,
        )
        return 1
    if rc == 32:
        print(
            "\n  Traefik started but doesn't stay up: it stopped, or keeps restarting.\n"
            "  The filtered log block above should show the cause.",
            file=sys.stderr,
        )
        return 1
    if rc == 40:
        print("\n  docker compose up -d returned non-zero - see output above.", file=sys.stderr)
        return 1
    if rc == 255:
        print(
            "\n  ssh transport-level failure during the unified deploy.\n"
            "  Causes: ISP / fail2ban / network blip. Verify SSH manually:\n"
            f"    {ssh_command_hint(args)} true",
            file=sys.stderr,
        )
        return 1
    if rc != 0:
        print(f"\n  Unified deploy script exited with rc={rc}.", file=sys.stderr)
        return 1

    if args.no_up:
        print("\nFiles pushed; bring-up skipped (--no-up). To start the stack:")
        print(f"  {ssh_command_hint(args)} 'cd {args.remote_dir} && docker compose up -d'")
        return 0

    if not args.logs:
        print("\nDeploy finished. To follow Traefik's log, deploy with --logs, or run:")
        print(f"  {ssh_command_hint(args)} 'cd {args.remote_dir} && docker compose logs -f --tail=50 traefik'")
        return 0

    print("\nDeploy finished. Following the live Traefik log, which runs until you press Ctrl-C.")
    print("Ctrl-C stops only this view; Traefik keeps running.\n")
    try:
        subprocess.run(
            [
                *ssh_prefix,
                tools.ssh,
                *sshopts,
                args.ssh_target,
                f"cd {args.remote_dir} && docker compose logs -f --tail=50 traefik",
            ],
            check=False,
        )
    except KeyboardInterrupt:
        pass
    finally:
        repair_console_output()
    return 0
