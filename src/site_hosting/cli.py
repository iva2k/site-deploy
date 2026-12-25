"""Manage static sites and their edge."""

import argparse
import runpy
import sys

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
    commands = parser.add_subparsers(required=True)
    edge = commands.add_parser("edge", help="Operate Traefik")
    edge.add_subparsers(required=True).add_parser("deploy", help="Render or deploy the edge")
    sites = commands.add_parser("sites", help="List sites and aliases")
    sites.add_argument("--config", default=DEFAULT, help="inventory file or - for stdin")
    options = parser.parse_args(args)
    inventory = load(options.config)
    print("Server", inventory.server)
    for d in inventory.domains.values():
        print(
            " ".join(d.names), d.tls_mode or "default", d.dns_provider or "", d.alias_of or d.site or "no site yet"
        )
    return 0
