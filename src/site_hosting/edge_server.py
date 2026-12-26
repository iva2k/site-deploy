from __future__ import annotations

import argparse
import getpass
import pydoc
import secrets
import shlex
import subprocess
import sys
from dataclasses import dataclass
from urllib.parse import urlparse

from . import package_version
from .edge_interview import ask_yes
from .edge_render import APACHE_URL_DEFAULT, config_get, normalize_url
from .edge_ssh import SshTools, repair_console_output, run_streaming_ssh

# ---- the server step --------------------------------------------------------
#
# What a site-hosting server needs besides the edge (docs/server-setup.md,
# "Once per server"): packages, Apache's modules and its port behind the edge,
# and this repo in /opt/site-hosting, whose scripts run as root. "inspect"
# runs as the login user and changes nothing. "review" (git fetch and the
# incoming diff) and "apply" run as root, through sudo. Every step checks
# first, so a run on a server that is set up changes nothing.

SITE_HOSTING_DIR = "/opt/site-hosting"
SITE_HOSTING_REPO = "https://github.com/iva2k/site-hosting.git"
# Where the edge sends the apache routes, and so where Apache listens. Port 880
# is below 1024, so only root may bind it: on a higher port (8080 before) any
# local account could listen while Apache is stopped, and the edge would hand
# it every site's requests, under the sites' certificates.


def apache_listen(config: dict) -> str:
    """The Listen the server step gives Apache: 127.0.0.1, on the port of the
    edge config's apache.url, or of APACHE_URL_DEFAULT without one."""
    url = normalize_url(str(config_get(config, "apache.url") or APACHE_URL_DEFAULT))
    try:
        port = urlparse(url).port
    except ValueError:
        port = None
    return f"127.0.0.1:{port or urlparse(APACHE_URL_DEFAULT).port}"


SERVER_SCRIPT_BODY = r"""
PACKAGES="apache2 git rsync python3 python3-yaml ca-certificates"
MODULES="headers rewrite remoteip deflate expires"
# LISTEN (127.0.0.1:<port>) comes from build_server_script, from the edge config.
PORTS=/etc/apache2/ports.conf
# A Listen on port 80 (with or without a protocol), which the edge (Traefik) takes.
LISTEN80='^[[:space:]]*Listen[[:space:]]+([^[:space:]]*:)?80([[:space:]]+[[:alnum:]]+)?[[:space:]]*$'

g() { git -c safe.directory="$DIR" -C "$DIR" "$@"; }

missing_packages() {
  local p out=""
  for p in $PACKAGES; do
    # shellcheck disable=SC2016
    dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q ' installed$' || out="$out $p"
  done
  echo "${out# }"
}

modules_off() {
  local m out=""
  for m in $MODULES; do
    [ -e "/etc/apache2/mods-enabled/$m.load" ] || out="$out $m"
  done
  echo "${out# }"
}

# The address of every Listen on $LISTEN's port in the files Apache reads.
listens_on_port() {
  cat -- "$PORTS" /etc/apache2/conf-enabled/*.conf /etc/apache2/sites-enabled/* 2>/dev/null |
    sed -nE 's/^[[:space:]]*Listen[[:space:]]+([^[:space:]]+).*/\1/p' | grep -E "(^|:)${LISTEN##*:}\$"
}

inspect() {
  local uid missing off onport files
  uid=$(id -u)
  echo "set: uid=$uid"
  if [ "$uid" != 0 ]; then
    if ! command -v sudo >/dev/null; then
      echo "error: you aren't root and sudo isn't installed: log in as root, or install sudo"
    elif sudo -n true 2>/dev/null; then
      echo "set: sudo=nopass"
    fi
  fi
  if ! command -v apt-get >/dev/null || ! command -v dpkg-query >/dev/null; then
    echo "error: no apt-get: this step knows Debian and Ubuntu only. Set the server up by hand (docs/server-setup.md) and pass --no-server"
    return
  fi
  missing=$(missing_packages)
  if [ -n "$missing" ]; then echo "plan: install packages: $missing"; else echo "ok: packages: $PACKAGES"; fi
  if [ ! -f "$PORTS" ]; then
    echo "plan: once apache2 is in: enable modules $MODULES, and Listen $LISTEN in ports.conf instead of Listen 80"
  else
    off=$(modules_off)
    if [ -n "$off" ]; then echo "plan: enable Apache modules: $off"; else echo "ok: Apache modules: $MODULES"; fi
    onport=$(listens_on_port | tr '\n' ' ')
    if [ -z "$onport" ]; then
      echo "plan: ports.conf: add Listen $LISTEN, where the edge sends requests"
    elif ! listens_on_port | grep -qxF "$LISTEN"; then
      echo "warn: Apache listens on ${onport% }, which other hosts may reach; the edge needs only $LISTEN"
    else
      echo "ok: Apache listens on $LISTEN"
    fi
    if grep -qsE "$LISTEN80" "$PORTS"; then
      echo "plan: ports.conf: comment out Listen 80, so the edge (Traefik) can take :80; vhosts on *:80 stop answering"
    fi
    files=$(grep -lsE "$LISTEN80" /etc/apache2/conf-enabled/*.conf /etc/apache2/sites-enabled/* | tr '\n' ' ')
    [ -z "$files" ] || echo "warn: Listen 80 in ${files% }, which the edge needs: remove it by hand"
    [ ! -e /etc/apache2/mods-enabled/ssl.load ] ||
      echo "warn: mod_ssl is enabled, so Apache may hold :443, which the edge needs: sudo a2dismod ssl, if no site uses it"
  fi
  inspect_repo
  if [ "$(readlink /usr/local/bin/site-hosting)" != "$DIR/bin/site-hosting" ]; then
    echo "plan: link /usr/local/bin/site-hosting to $DIR/bin/site-hosting"
  fi
}

inspect_repo() {
  local owner mode head url up rc
  if [ ! -e "$DIR" ]; then
    echo "plan: clone $REPO at $REF into $DIR"
    return
  fi
  if [ ! -d "$DIR/.git" ]; then
    echo "error: $DIR exists but isn't a git clone: move it away, then run this again"
    return
  fi
  read -r owner mode < <(stat -c '%U %a' -- "$DIR")
  if [ "$owner" != root ] || (( (8#$mode & 8#022) != 0 )); then
    echo "error: $DIR belongs to $owner with mode $mode, but its scripts run as root, so only root may change it: sudo chown -R root:root $DIR && sudo chmod -R go-w $DIR"
    return
  fi
  if ! command -v git >/dev/null; then
    echo "warn: git is missing, so $DIR wasn't checked for updates: run this again after the install"
    return
  fi
  if ! head=$(g rev-parse HEAD 2>/dev/null); then
    echo "error: git can't read $DIR"
    return
  fi
  if ! url=$(g remote get-url origin); then
    echo "error: $DIR has no origin"
    return
  fi
  if [ -n "$(g status --porcelain --untracked-files=no 2>/dev/null)" ]; then
    echo "error: $DIR has local changes (git -C $DIR status): commit or drop them, then run this again"
    return
  fi
  if [ -x "$DIR/bin/site-hosting" ]; then
    rc=0
    "$DIR/bin/site-hosting" apache status --port "${LISTEN##*:}" >/dev/null || rc=$?
    case $rc in
      0) ;;
      3) echo "warn: changed Apache settings stay as they are: review them with site-hosting apache status" ;;
      *) echo "plan: install missing Apache settings" ;;
    esac
  fi
  up=$(git ls-remote -- "$url" "refs/tags/$REF" "refs/heads/$REF" 2>/dev/null | cut -f1)
  if [[ $REF =~ ^[0-9a-f]{40}$ ]]; then up=$REF; fi
  if [[ $up == *$'\n'* ]]; then
    echo "error: ambiguous server ref $REF"
    return
  fi
  if [ -z "$up" ]; then
    echo "error: cannot resolve $REF at $url"
  elif [ "$ALLOW_BACK" = 0 ] && [ "$up" != "$head" ] && g merge-base --is-ancestor "$up" HEAD 2>/dev/null; then
    echo "warn: $DIR is ahead of $REF. Leaving it alone"
  elif [ "$up" = "$head" ]; then
    echo "ok: $DIR at ${head:0:12}, the same as $url"
  else
    echo "plan: update $DIR from ${head:0:12} to ${up:0:12}, after you read the diff"
    echo "set: upstream=$up"
  fi
}

# Show the exact tree change, including a requested downgrade.
review() {
  g fetch --quiet origin "$TARGET" || return 1
  if ! g merge-base --is-ancestor HEAD "$TARGET" && [ "$ALLOW_BACK" != 1 ]; then
    echo "error: server is ahead or diverged. Review and select --server-ref explicitly"
    return 1
  fi
  echo "set: count=$(g rev-list --count "HEAD...$TARGET")"
  echo "diff:"
  g --no-pager log --oneline --left-right "HEAD...$TARGET" &&
    g --no-pager diff HEAD "$TARGET"
}

apply() {
  local missing pkgs m restart=0 rc=0
  exec </dev/null
  umask 022
  export DEBIAN_FRONTEND=noninteractive
  missing=$(missing_packages)
  if [ -n "$missing" ]; then
    echo "== installing $missing"
    read -r -a pkgs <<< "$missing"
    if ! apt-get update -q || ! apt-get install -y -q "${pkgs[@]}"; then
      echo "error: apt-get failed"
      return 1
    fi
  fi
  if [ ! -f "$PORTS" ]; then
    echo "error: $PORTS is missing: is apache2 installed?"
    return 1
  fi
  for m in $(modules_off); do
    a2enmod -q "$m" >/dev/null || { echo "error: a2enmod $m failed"; return 1; }
    echo "  enabled Apache module $m"
    restart=1
  done
  if [ ! -e "$DIR" ]; then
    git clone --no-checkout --quiet -- "$REPO" "$DIR" || return 1
    g checkout --detach --quiet "$REF" || g checkout --detach --quiet "origin/$REF" || return 1
    echo "  cloned $REPO into $DIR"
  elif [ -n "$TARGET" ]; then
    g checkout --detach --quiet "$TARGET" || { echo "error: checkout in $DIR failed"; return 1; }
    echo "  updated $DIR"
  fi
  extra=()
  if [ "$restart" = 1 ]; then extra+=(--restart); fi
  "$DIR/bin/site-hosting" apache install --port "${LISTEN##*:}" "${extra[@]}" || rc=$?
  case $rc in
    0) ;;
    3) echo "warn: changed Apache settings were kept: to replace them, sudo $DIR/bin/site-hosting apache install --port ${LISTEN##*:} --reinstall" ;;
    *) echo "error: installing the Apache settings failed"; return 1 ;;
  esac
  echo "  $DIR at $(g log -1 --format='%h %s')"
  if [ "$(readlink /usr/local/bin/site-hosting)" != "$DIR/bin/site-hosting" ]; then
    ln -sT "$DIR/bin/site-hosting" /usr/local/bin/site-hosting || return 1
  fi
  [ -x /usr/bin/rrsync ] ||
    echo "warn: /usr/bin/rrsync is missing, so every deploy key's gate refuses uploads: rsync 3.2.4 or newer ships it"
  return 0
}
"""


def build_server_script(
    mode: str,
    *,
    target: str = "",
    sudo_password: str | None = None,
    listen: str = "",
    server_ref: str | None = None,
    directory: str = SITE_HOSTING_DIR,
) -> str:
    """The server step's bash script for ``mode``: inspect, review or apply.

    inspect runs as the login user. review and apply hand the same functions
    to ``sudo bash -c``, with the password on sudo's stdin when sudo asks for
    one, or run them directly when the login user is root. ``target`` is the
    release commit the operator was shown: apply checks it out and goes no
    further. ``listen`` is Apache's Listen (apache_listen of the edge config).
    """
    body = "\n".join(
        [
            "set -u",
            f"LISTEN={shlex.quote(listen or apache_listen({}))}",
            f"DIR={shlex.quote(directory)}",
            f"REPO={shlex.quote(SITE_HOSTING_REPO)}",
            f"TARGET={shlex.quote(target)}",
            f"REF={shlex.quote(server_ref or 'v' + package_version())}",
            f"ALLOW_BACK={int(bool(server_ref))}",
            SERVER_SCRIPT_BODY,
            mode,
        ]
    )
    if mode == "inspect":
        return body + "\n"
    eof = f"SERVER_EOF_{secrets.token_hex(8)}"
    return (
        "\n".join(
            [
                "set -u",
                f"PASSWORD={shlex.quote(sudo_password or '')}",
                f"root_script=$(cat <<'{eof}'",
                body,
                eof,
                ")",
                'if [ "$(id -u)" = 0 ]; then bash -c "$root_script"',
                'elif sudo -n true 2>/dev/null; then sudo -n -H -- bash -c "$root_script"',
                'elif [ -n "$PASSWORD" ]; then printf \'%s\\n\' "$PASSWORD" | sudo -S -H -p \'\' -- bash -c "$root_script"',
                'else echo "error: sudo needs a password"; exit 1',
                "fi",
            ]
        )
        + "\n"
    )


@dataclass
class ServerReport:
    """What a server-step script printed: ``set:`` values, status lines, and the rest."""

    values: dict[str, str]
    lines: list[tuple[str, str]]  # (ok | plan | warn | error, message)
    other: list[str]  # lines that are none of these (ssh / sudo chatter, failures)
    diff: str | None  # what follows a "diff:" line


def parse_server_report(text: str) -> ServerReport:
    """Split a server-step script's output into its parts."""
    report = ServerReport(values={}, lines=[], other=[], diff=None)
    raw = text.splitlines(keepends=True)
    for i, line in enumerate(raw):
        stripped = line.rstrip("\r\n")
        if stripped == "diff:":
            report.diff = "".join(raw[i + 1 :])
            break
        kind, sep, msg = stripped.partition(": ")
        if sep and kind == "set":
            key, _, value = msg.partition("=")
            report.values[key] = value
        elif sep and kind in ("ok", "plan", "warn", "error"):
            report.lines.append((kind, msg))
        elif stripped:
            report.other.append(stripped)
    return report


def run_captured_ssh(cmd: list[str], script: str, timeout: int = 300) -> tuple[int, str]:
    """Run ``script`` through ``cmd`` (an ``ssh ... bash -s``) and return its exit code and output."""
    try:
        proc = subprocess.run(
            cmd,
            input=script.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, "error: the server didn't answer in time\n"
    finally:
        repair_console_output()
    return proc.returncode, proc.stdout.decode("utf-8", errors="replace")


def print_server_lines(report: ServerReport) -> None:
    """Print a report's status lines, one per line, with a short label."""
    labels = {"ok": "ok  ", "plan": "todo", "warn": "warn", "error": "FAIL"}
    for kind, msg in report.lines:
        print(f"  {labels[kind]}  {msg}")


def server_step(
    args: argparse.Namespace,
    tools: SshTools,
    ssh_prefix: list[str],
    sshopts: list[str],
    sudo_password: str | None,
) -> tuple[int, str | None]:
    """Bring the server's site-hosting side up to date; return (exit code, sudo password).

    Inspects as the login user; with nothing to do, that's all, and no sudo
    password is asked. Otherwise it shows what it would change and, for an
    update of /opt/site-hosting, the incoming commits with their diff, then
    applies everything as root once the operator says yes. Declining leaves
    the server as it is and returns 0, so the edge deploy goes on.
    """
    directory = args.inventory.server["directory"] if getattr(args, "inventory", None) else SITE_HOSTING_DIR
    print(f"\n=== Server: packages, Apache's port, {directory} ===")
    cmd = [*ssh_prefix, tools.ssh, *sshopts, args.ssh_target, "bash", "-s"]
    rc, out = run_captured_ssh(
        cmd,
        build_server_script(
            "inspect", directory=directory, server_ref=args.server_ref, listen=getattr(args, "apache_listen", "")
        ),
        timeout=120,
    )
    report = parse_server_report(out)
    if "uid" not in report.values:
        print(f"  Couldn't inspect the server (exit {rc}):", file=sys.stderr)
        for line in report.other or out.splitlines():
            print(f"    {line}", file=sys.stderr)
        return 1, sudo_password
    print_server_lines(report)
    if any(kind == "error" for kind, _ in report.lines):
        print("\n  Fix the FAIL lines above, or pass --no-server to deploy the edge alone.", file=sys.stderr)
        return 1, sudo_password
    todo = [msg for kind, msg in report.lines if kind == "plan"]
    if not todo:
        print("  Nothing to do.")
        return 0, sudo_password

    if report.values["uid"] != "0" and report.values.get("sudo") != "nopass" and not sudo_password:
        try:
            sudo_password = getpass.getpass(f"\n  sudo password for {args.ssh_target}: ")
        except (EOFError, KeyboardInterrupt):
            print("\n  No sudo password: server left as it is.", file=sys.stderr)
            return 1, None

    upstream = report.values.get("upstream", "")
    if upstream:
        rc, out = run_captured_ssh(
            cmd,
            build_server_script(
                "review",
                target=upstream,
                sudo_password=sudo_password,
                directory=directory,
                server_ref=args.server_ref,
                listen=getattr(args, "apache_listen", ""),
            ),
        )
        review = parse_server_report(out)
        if rc != 0 or review.diff is None:
            print(f"  Couldn't fetch the update into {directory} (exit {rc}):", file=sys.stderr)
            for kind, msg in review.lines:
                print(f"    {kind}: {msg}", file=sys.stderr)
            for line in review.other:
                print(f"    {line}", file=sys.stderr)
            return 1, sudo_password
        count = review.values.get("count", "?")
        print(
            f"\n  The update brings {count} commit(s) to {directory}, whose scripts run as root."
            "\n  Read them before you say yes" + (" (q leaves the pager)." if sys.stdout.isatty() else ":")
        )
        if sys.stdout.isatty():
            pydoc.pager(review.diff)
        else:
            print(review.diff)
        print("\n  To do:")
        for msg in todo:
            print(f"    - {msg}")

    if not ask_yes(f"\nApply these changes on {args.ssh_target}?", default=False):
        print("  Server left as it is.")
        return 0, sudo_password
    print()
    rc = run_streaming_ssh(
        cmd,
        build_server_script(
            "apply",
            target=upstream,
            sudo_password=sudo_password,
            directory=directory,
            server_ref=args.server_ref,
            listen=getattr(args, "apache_listen", ""),
        ),
    )
    if rc != 0:
        print(f"\n  The server step failed (exit {rc}): see the lines above.", file=sys.stderr)
        return 1, sudo_password
    print("  Server step done.")
    return 0, sudo_password
