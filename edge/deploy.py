#!/usr/bin/env python3
"""Deploy the LAN edge Traefik stack to a remote server over SSH.

Interviews the operator for site-specific values (ACME email, public
hostnames, LAN target URLs), renders a patched copy of the lan-edge/ files
in a temp directory, and pushes them to the server with scp. Optionally
runs ``docker compose up -d`` on the remote and tails the Traefik logs.

Stdlib only — requires ``ssh`` and ``scp`` on PATH (OpenSSH or Git Bash on
Windows is fine). The remote host needs Docker + the compose plugin; the
script checks for both before pushing and prints install instructions if
either is missing.

SSH connection multiplexing is enabled by default on platforms where the
local ssh binary supports ``ControlMaster``: the first remote command opens
a master connection (one password / 2FA prompt) and every subsequent
ssh / scp invocation reuses it via a Unix-domain control socket in a
script-local temp dir. The master is torn down on exit.

Auto-disabled for Windows native OpenSSH (banner ``OpenSSH_for_Windows_*``)
because it fails subsequent commands with ``getsockname failed: Not a
socket``. Override with ``--force-multiplex``, or run from Git Bash / WSL
where multiplexing works. ``--no-multiplex`` disables it everywhere.

Usage:
    python deploy.py user@edge-host
    python deploy.py user@edge-host --remote-dir ~/blondie-edge --no-up
    python deploy.py edge-host -i ~/.ssh/id_ed25519 -p 2222
    python deploy.py edge-host --reuse                 # keep remote .env / routes.yml
    python deploy.py edge-host --no-multiplex          # one prompt per command
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent

DESCRIPTION = (__doc__ or "Deploy the LAN edge Traefik stack.").splitlines()[0]

DOCKER_INSTALL_HELP = """\
Docker or the docker compose plugin is missing on the remote host.

Recommended (works on any Linux — adds Docker's official apt/dnf repo and
installs the engine + CLI + containerd + compose plugin + buildx in one shot):

    curl -fsSL https://get.docker.com | sh
    sudo usermod -aG docker $USER    # log out / back in for the group change to apply
    sudo systemctl enable --now docker

Distro packages (no third-party repo, but compose-plugin name varies):

    Ubuntu 22.04+ / Debian 12+:
        sudo apt-get install -y docker.io docker-compose-v2
    Fedora 39+:
        sudo dnf install -y moby-engine docker-compose
    Arch:
        sudo pacman -S docker docker-compose

If 'apt' reports 'Unable to locate package docker-compose-plugin', it means
that package lives only in Docker's official repository (download.docker.com)
— not in your distro's repos. Either:
  (a) use the get.docker.com one-liner above (simplest), or
  (b) install docker-compose-v2 from your distro (Ubuntu 22.04+ / Debian 12+), or
  (c) follow the manual repo steps at https://docs.docker.com/engine/install/

Reference: https://docs.docker.com/engine/install/
"""


def prompt(label: str, default: str | None = None) -> str:
    """Read a non-empty value from stdin. Accept Enter as the default if one is supplied."""
    suffix = f" [{default}]" if default else ""
    while True:
        raw = input(f"  {label}{suffix}: ").strip()
        if raw:
            return raw
        if default is not None:
            return default
        print("    (required)")


def confirm(label: str) -> bool:
    """Read a y/N answer from stdin; default is No."""
    return input(f"\n{label} [y/N] ").strip().lower() == "y"


def render_env(acme_email: str) -> str:
    """Return the contents of a fresh .env with the supplied ACME email."""
    return (
        "# Rendered by lan-edge/deploy.py. Edit on the server to change values.\n"
        f"ACME_EMAIL={acme_email}\n"
        "TRAEFIK_DASHBOARD_AUTH=\n"
    )


def render_routes(template: str, dev1_host: str, dev1_url: str, prod1_host: str, prod1_url: str) -> str:
    """Patch the placeholder hostnames and target URLs in the routes.yml template."""
    return (
        template.replace("dev1.example.com", dev1_host)
        .replace("prod1.example.com", prod1_host)
        .replace("http://192.168.1.50:8080", dev1_url)
        .replace("http://192.168.1.51:8080", prod1_url)
    )


def ssh_args(identity: str | None, port: int | None) -> list[str]:
    """Build the optional [-i KEY] [-p PORT] argv tail for ssh."""
    out: list[str] = []
    if identity:
        out += ["-i", identity]
    if port:
        out += ["-p", str(port)]
    return out


def scp_args(identity: str | None, port: int | None) -> list[str]:
    """Build the optional [-i KEY] [-P PORT] argv tail for scp (note: -P, capital)."""
    out: list[str] = []
    if identity:
        out += ["-i", identity]
    if port:
        out += ["-P", str(port)]
    return out


def run(cmd: list[str]) -> None:
    """Print and execute a command, raising CalledProcessError on non-zero exit."""
    print(f"  $ {' '.join(cmd)}")
    subprocess.run(cmd, check=True)


def ssh_supports_multiplex() -> bool:
    """Return True iff the local ssh binary reliably supports ControlMaster.

    Windows native OpenSSH (``ssh.exe`` shipped with Windows 10/11, banner
    ``OpenSSH_for_Windows_*``) handles the control socket inconsistently and
    fails subsequent commands with ``getsockname failed: Not a socket``.
    Cygwin / MSYS2 / Git-Bash ssh (banner ``OpenSSH_*`` without the
    ``_for_Windows`` suffix) and Linux / macOS ssh work fine.
    """
    try:
        result = subprocess.run(["ssh", "-V"], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return False
    banner = (result.stderr + result.stdout).lower()
    return "for_windows" not in banner


def check_remote_docker(ssh_target: str, sshopts: list[str]) -> bool:
    """Return True iff docker + docker compose are usable on the remote.

    Prints install instructions and returns False if either is missing.
    Returns False with the captured ssh stderr if the SSH connection itself fails.
    """
    script = (
        "set -e\n"
        "command -v docker >/dev/null 2>&1 || exit 10\n"
        "docker compose version >/dev/null 2>&1 || exit 11\n"
    )
    proc = subprocess.run(
        ["ssh", *sshopts, ssh_target, "bash", "-s"],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode == 0:
        return True
    if proc.returncode in (10, 11):
        print(DOCKER_INSTALL_HELP, file=sys.stderr)
        return False
    # SSH-level failure (auth, network, unknown host, …)
    print(f"  remote check failed (exit {proc.returncode}):", file=sys.stderr)
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr)
    return False


def backup_remote_configs(ssh_target: str, sshopts: list[str], remote_dir: str) -> None:
    """Snapshot existing .env and dynamic/routes.yml on the remote with a timestamp suffix.

    Silently skips files that don't exist (first deploy) or directories that don't exist.
    """
    script = (
        "set -e\n"
        f"cd {remote_dir} 2>/dev/null || exit 0\n"
        "TS=$(date +%Y%m%d-%H%M%S)\n"
        "for f in .env dynamic/routes.yml; do\n"
        '  if [ -f "$f" ]; then\n'
        '    cp "$f" "$f.bak-$TS"\n'
        '    echo "  backed up $f -> $f.bak-$TS"\n'
        "  fi\n"
        "done\n"
    )
    subprocess.run(
        ["ssh", *sshopts, ssh_target, "bash", "-s"],
        input=script,
        text=True,
        check=True,
    )


def main() -> int:
    """Entry point: parse args, interview (unless --reuse), check remote, push, bring up."""
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument("ssh_target", help="SSH destination, e.g. user@edge-host or host alias from ~/.ssh/config")
    parser.add_argument("--remote-dir", default="~/blondie-edge", help="remote directory (default: %(default)s)")
    parser.add_argument("-i", "--identity", help="SSH private key file")
    parser.add_argument("-p", "--port", type=int, help="SSH port")
    parser.add_argument(
        "--reuse",
        action="store_true",
        help="skip interview; keep the remote .env and dynamic/routes.yml as-is. "
        "Only docker-compose.yml and README.md are pushed.",
    )
    parser.add_argument("--no-up", action="store_true", help="skip 'docker compose up -d' on the remote")
    parser.add_argument("--no-logs", action="store_true", help="don't tail traefik logs after bring-up")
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
    args = parser.parse_args()

    print(f"\nDeploying lan-edge → {args.ssh_target}:{args.remote_dir}\n")

    # Decide whether to use SSH connection multiplexing. With multiplexing,
    # the first remote command opens a master connection that every
    # subsequent ssh/scp invocation reuses via a Unix-domain control socket
    # — one password / 2FA prompt for the whole deploy. Auto-disabled when
    # the local ssh binary is Windows native OpenSSH because that version
    # fails subsequent commands with "getsockname failed: Not a socket".
    use_multiplex = not args.no_multiplex
    if use_multiplex and not args.force_multiplex and not ssh_supports_multiplex():
        print(
            "  Note: local ssh is Windows native OpenSSH; multiplexing disabled.\n"
            "        Each ssh/scp command will authenticate independently.\n"
            "        Use --force-multiplex to override, or run from Git Bash / WSL\n"
            "        for a single auth prompt per deploy.\n"
        )
        use_multiplex = False

    mux_dir: TemporaryDirectory[str] | None = None
    mux_opts: list[str] = []
    mux_socket: str | None = None
    if use_multiplex:
        mux_dir = TemporaryDirectory(prefix="lan-edge-mux-")
        mux_socket = str(Path(mux_dir.name) / "s")
        mux_opts = [
            "-o",
            "ControlMaster=auto",
            "-o",
            f"ControlPath={mux_socket}",
            "-o",
            "ControlPersist=600",
        ]

    sshopts = mux_opts + ssh_args(args.identity, args.port)
    scpopts = mux_opts + scp_args(args.identity, args.port)

    try:
        return _deploy(args, sshopts, scpopts)
    finally:
        if mux_socket is not None:
            subprocess.run(
                ["ssh", "-o", f"ControlPath={mux_socket}", "-O", "exit", args.ssh_target],
                check=False,
                capture_output=True,
                text=True,
            )
        if mux_dir is not None:
            mux_dir.cleanup()


def _deploy(args: argparse.Namespace, sshopts: list[str], scpopts: list[str]) -> int:
    """Run the actual deploy flow: pre-flight check, interview, push, bring up.

    Split out from ``main`` so the multiplex master can be torn down in a
    single ``finally`` regardless of where the flow exits.
    """
    print(f"Connecting to {args.ssh_target} (one auth prompt expected if no key auth)…")
    print("Checking docker / docker compose on the remote…")
    if not check_remote_docker(args.ssh_target, sshopts):
        return 1
    print("  OK")

    env_text: str | None = None
    routes_text: str | None = None

    if args.reuse:
        print("\n--reuse: skipping interview; remote .env and routes.yml will be preserved.")
    else:
        print("\nInterview (press Enter to accept defaults shown in brackets):\n")
        acme_email = prompt("Let's Encrypt contact email")
        dev1_host = prompt("dev1 public hostname (e.g. dev1.example.com)")
        dev1_url = prompt("dev1 LAN target URL", "http://192.168.1.50:8080")
        prod1_host = prompt("prod1 public hostname (e.g. prod1.example.com)")
        prod1_url = prompt("prod1 LAN target URL", "http://192.168.1.51:8080")

        env_text = render_env(acme_email)
        routes_template = (HERE / "dynamic" / "routes.yml").read_text(encoding="utf-8")
        routes_text = render_routes(routes_template, dev1_host, dev1_url, prod1_host, prod1_url)

        print("\nRendered .env:")
        for line in env_text.splitlines():
            print(f"  {line}")
        print("\nRouter / service summary:")
        print(f"  dev1   {dev1_host}  →  {dev1_url}")
        print(f"  prod1  {prod1_host}  →  {prod1_url}")

        if not confirm(f"Push to {args.ssh_target}:{args.remote_dir} ?"):
            print("Aborted.")
            return 1

    with TemporaryDirectory() as tmp:
        staging = Path(tmp)
        shutil.copy(HERE / "docker-compose.yml", staging / "docker-compose.yml")
        shutil.copy(HERE / "README.md", staging / "README.md")
        if not args.reuse:
            (staging / "dynamic").mkdir()
            assert env_text is not None and routes_text is not None
            (staging / ".env").write_text(env_text, encoding="utf-8")
            (staging / "dynamic" / "routes.yml").write_text(routes_text, encoding="utf-8")

        print()
        run(["ssh", *sshopts, args.ssh_target, f"mkdir -p '{args.remote_dir}/dynamic'"])

        if not args.reuse:
            print("\nBacking up existing remote configs:")
            backup_remote_configs(args.ssh_target, sshopts, args.remote_dir)

        run(
            [
                "scp",
                *scpopts,
                str(staging / "docker-compose.yml"),
                str(staging / "README.md"),
                f"{args.ssh_target}:{args.remote_dir}/",
            ]
        )
        if not args.reuse:
            run(
                [
                    "scp",
                    *scpopts,
                    str(staging / ".env"),
                    f"{args.ssh_target}:{args.remote_dir}/",
                ]
            )
            run(
                [
                    "scp",
                    *scpopts,
                    str(staging / "dynamic" / "routes.yml"),
                    f"{args.ssh_target}:{args.remote_dir}/dynamic/",
                ]
            )

    print(f"\nFiles installed at {args.ssh_target}:{args.remote_dir}")

    if args.no_up:
        print("\nSkipping bring-up. To start the stack manually:")
        print(f"  ssh {args.ssh_target} 'cd {args.remote_dir} && docker compose up -d'")
        return 0

    print("\nStarting the stack…")
    run(["ssh", *sshopts, args.ssh_target, f"cd '{args.remote_dir}' && docker compose up -d"])

    if args.no_logs:
        return 0

    print("\nTailing Traefik logs (Ctrl-C to exit):")
    try:
        subprocess.run(
            ["ssh", *sshopts, args.ssh_target, f"cd '{args.remote_dir}' && docker compose logs -f --tail=50 traefik"],
            check=False,
        )
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(130)
    except subprocess.CalledProcessError as e:
        print(f"\nCommand failed (exit {e.returncode}): {' '.join(e.cmd)}", file=sys.stderr)
        sys.exit(e.returncode)
