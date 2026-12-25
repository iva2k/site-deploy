"""Manage static sites and their edge."""

import argparse
from contextlib import redirect_stdout
import json
import os
from .remote import remote
import runpy
import subprocess
from . import operations
import sys
from pathlib import Path
from . import agents, apache, login

from .checks import check
from .sites import DEFAULT, load
from . import resource, version_label


def main() -> int:
    try:
        return run()
    except (OSError, ValueError, subprocess.CalledProcessError, EOFError) as error:
        print(error, file=sys.stderr)
        return 2


def run() -> int:
    args = sys.argv[1:]
    if args[:2] in (["edge", "deploy"], ["edge", "diff"]):
        sys.argv = ["site-hosting edge " + args[1], *args[2:]]
        return runpy.run_path(str(resource("edge/deploy.py")))["main"](diff_only=args[1] == "diff")
    parser = argparse.ArgumentParser(prog="site-hosting", description=__doc__)
    parser.add_argument("--version", action="version", version=version_label())
    commands = parser.add_subparsers(required=True, dest="command")
    edge = commands.add_parser("edge", help="Operate Traefik")
    sub = edge.add_subparsers(required=True)
    sub.add_parser("diff", help="Compare rendered files with the live edge")
    sub.add_parser("deploy", help="Render or deploy the edge")
    sites = commands.add_parser("sites", help="List sites and aliases")
    sites.add_argument("--config", default=DEFAULT, help="inventory file or - for stdin")
    health = commands.add_parser("check", help="Check HTTPS, Apache and deployed content")
    health.add_argument("--config", default=DEFAULT, help="inventory file or -")
    health.add_argument("domains", nargs="*")
    health.add_argument("--only", help="comma-separated cert,names,headers,vhost,deploy")
    health.add_argument("--server", help="run on this SSH host")
    health.add_argument("--json", action="store_true")
    notes = commands.add_parser("agents", help="Refresh AGENTS.md with operator notes")
    notes.add_argument("root", type=Path)
    notes.add_argument("--server-notes", required=True, type=Path)
    notes.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
    notes.add_argument("--check", action="store_true")
    for name, help_text in (
        ("plan", "Check launch prerequisites"),
        ("add", "Launch a site"),
        ("new-key", "Rotate the deploy key"),
        ("apply-conf", "Review and install changed vhosts"),
    ):
        task = commands.add_parser(name, help=help_text)
        task.add_argument("--server", help="run on this SSH host")
        task.add_argument("--json", action="store_true", help="non-interactive JSON result")
        task.add_argument("--config", default=DEFAULT, help="inventory file or -")
        if name == "apply-conf":
            task.add_argument("domains", nargs="*")
            task.add_argument("--shared", action="store_true")
        else:
            task.add_argument("domain", nargs=None if name == "new-key" else "?")
            task.set_defaults(server_notes=None, public=False)
            if name == "add":
                task.add_argument("--server-notes", type=Path)
                task.add_argument("--public", action="store_true")
    web = commands.add_parser("apache", help="Manage Apache server settings")
    actions = web.add_subparsers(dest="action", required=True)
    for name in ("install", "status", "test"):
        action = actions.add_parser(name, help=name + " Apache settings")
        action.add_argument("--port", type=int, default=880)
        action.add_argument("--config", default=DEFAULT)
        action.add_argument("--page", type=Path, help="custom parking page")
        action.add_argument(
            "--reinstall", action="store_true", help="replace changed files after showing the diff"
        )
        action.add_argument("--restart", action="store_true", help=argparse.SUPPRESS)
    machine = commands.add_parser("server", help="Manage SSH access")
    access = machine.add_subparsers(dest="action", required=True)
    for name in ("init", "status"):
        task = access.add_parser(name, help="Set up SSH login" if name == "init" else "Test SSH login")
        task.add_argument("name", help="SSH host alias")
        task.add_argument("--host", required=name == "init")
        task.add_argument("--port", type=int)
        task.add_argument("--user")
        task.add_argument("-i", "--identity")
    options = parser.parse_args(args)
    if options.command == "server":
        return login.manage(options)
    if options.command == "apache":
        return apache.manage(options)
    if options.command == "agents":
        return agents.update(options.root, options.server_notes, options.set, options.check)
    if getattr(options, "server", None):
        return remote(options, load(options.config))
    if getattr(options, "json", False) and options.command != "check":
        os.environ["SITE_HOSTING_BATCH"] = "1"
        with redirect_stdout(sys.stderr):
            try:
                code = local(options)
            except (OSError, ValueError, subprocess.CalledProcessError) as error:
                print(error)
                code = 2
        print(json.dumps({"command": options.command, "code": code}))
        return code
    return local(options)


def local(options):
    if options.command == "apply-conf" and options.shared:
        return operations.apply(None, options.domains, True)
    inventory = load(options.config)
    if options.command == "apply-conf":
        return operations.apply(inventory, options.domains)
    if options.command in ("plan", "add", "new-key"):
        return operations.execute(inventory, options)
    if options.command == "check":
        return check(inventory, options.domains, options.only, options.json)
    print("Server", inventory.server)
    for d in inventory.domains.values():
        print(
            " ".join(d.names), d.tls_mode or "default", d.dns_provider or "", d.alias_of or d.site or "no site yet"
        )
    return 0
