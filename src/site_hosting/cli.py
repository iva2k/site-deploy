"""Manage static sites and their edge."""

import argparse
import runpy
import sys
from pathlib import Path
from . import agents

from .checks import check
from .sites import DEFAULT, load
from . import resource, version_label


def main() -> int:
    try:
        return run()
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2


def run() -> int:
    args = sys.argv[1:]
    if args[:2] == ["edge", "deploy"]:
        sys.argv = ["site-hosting edge deploy", *args[2:]]
        return runpy.run_path(str(resource("edge/deploy.py")))["main"]()
    parser = argparse.ArgumentParser(prog="site-hosting", description=__doc__)
    parser.add_argument("--version", action="version", version=version_label())
    commands = parser.add_subparsers(required=True, dest="command")
    edge = commands.add_parser("edge", help="Operate Traefik")
    edge.add_subparsers(required=True).add_parser("deploy", help="Render or deploy the edge")
    sites = commands.add_parser("sites", help="List sites and aliases")
    sites.add_argument("--config", default=DEFAULT, help="inventory file or - for stdin")
    health = commands.add_parser("check", help="Check HTTPS, Apache and deployed content")
    health.add_argument("--config", default=DEFAULT, help="inventory file or -")
    health.add_argument("domains", nargs="*")
    health.add_argument("--only", help="comma-separated cert,names,headers,vhost,deploy")
    health.add_argument("--json", action="store_true")
    notes = commands.add_parser("agents", help="Refresh AGENTS.md with operator notes")
    notes.add_argument("root", type=Path)
    notes.add_argument("--server-notes", required=True, type=Path)
    notes.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
    notes.add_argument("--check", action="store_true")
    options = parser.parse_args(args)
    if options.command == "agents":
        return agents.update(options.root, options.server_notes, options.set, options.check)
    inventory = load(options.config)
    if options.command == "check":
        return check(inventory, options.domains, options.only, options.json)
    print("Server", inventory.server)
    for d in inventory.domains.values():
        print(
            " ".join(d.names), d.tls_mode or "default", d.dns_provider or "", d.alias_of or d.site or "no site yet"
        )
    return 0
