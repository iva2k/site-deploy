"""Manage static sites and their edge."""

import argparse
import runpy
import sys

from . import resource, version_label


def main() -> int:
    args = sys.argv[1:]
    if args[:2] == ["edge", "deploy"]:
        sys.argv = ["site-hosting edge deploy", *args[2:]]
        return runpy.run_path(str(resource("edge/deploy.py")))["main"]()
    parser = argparse.ArgumentParser(prog="site-hosting", description=__doc__)
    parser.add_argument("--version", action="version", version=version_label())
    commands = parser.add_subparsers(required=True)
    edge = commands.add_parser("edge", help="Operate Traefik")
    edge.add_subparsers(required=True).add_parser("deploy", help="Render or deploy the edge")
    parser.parse_args(args)
    return 0
