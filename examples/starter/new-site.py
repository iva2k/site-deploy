#!/usr/bin/env python3
"""Write a new static site from the starter template.

    python3 examples/starter/new-site.py <repo-dir> --domain example.com [options]

Files under template/repo/ go to the repo root, files under template/site/ to the
site root (the repo root, or --site-root). examples/AGENTS.md is copied to the
site root as it is, with a CLAUDE.md next to it. Existing files are never
overwritten: the run stops and lists them, or skips them with --skip-existing.

Templates use {{name}} for a value and {{#if name}}...{{/if}} for a part kept
only when the value is set. GitHub's ${{ ... }} expressions pass through.
"""

from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "template"
SHARED_AGENTS = HERE.parent / "AGENTS.md"

DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
BLOCK_IF_RE = re.compile(
    r"^\{\{#if (\w+)\}\}\n(.*?)^\{\{/if\}\}\n", re.DOTALL | re.MULTILINE
)  # tags on lines of their own
INLINE_IF_RE = re.compile(r"\{\{#if (\w+)\}\}(.*?)\{\{/if\}\}", re.DOTALL)
VAR_RE = re.compile(r"(?<!\$)\{\{(\w+)\}\}")


def render(text: str, values: dict[str, str], where: str) -> str:
    """Fill {{#if}} blocks and {{name}} values; fail on a name that has no value."""
    for if_re in (BLOCK_IF_RE, INLINE_IF_RE):
        text = if_re.sub(lambda m: m.group(2) if values.get(m.group(1)) else "", text)

    def value(m: re.Match[str]) -> str:
        name = m.group(1)
        if name not in values:
            raise SystemExit(f"{where}: no value for {{{{{name}}}}}")
        return values[name]

    text = VAR_RE.sub(value, text)
    if "{{#if" in text or "{{/if}}" in text:
        raise SystemExit(f"{where}: unbalanced {{{{#if}}}} block")
    return text


def site_values(args: argparse.Namespace) -> dict[str, str]:
    domains = [args.domain, *args.alias]
    for d in domains:
        if not DOMAIN_RE.match(d):
            raise SystemExit(f"not a domain name: {d}")
    if len(set(domains)) != len(domains):
        raise SystemExit("a domain is given twice")
    for text in (args.name, args.description):
        if text and re.search(r'[<>"&\\{}`]', text):
            raise SystemExit(
                f'--name and --description go into HTML as they are: leave out < > " & \\ {{ }} and `: {text}'
            )
    canonical = args.domain if args.canonical == "apex" else f"www.{args.domain}"
    no_www = set(args.no_www)
    if args.domain in no_www:
        canonical = args.domain
    names = [n for d in domains for n in ([d] if d in no_www else [d, f"www.{d}"])]
    redirects = [n for n in names if n != canonical]
    site_root = args.site_root.strip("/") or "."
    if site_root != "." and (site_root.startswith(".") or "\\" in site_root):
        raise SystemExit(f"--site-root must be a plain folder of the repo, such as web: {args.site_root}")
    in_folder = site_root != "."
    return {
        "domain": args.domain,
        "canonical": canonical,
        "site_name": args.name or args.domain,
        "initial": (args.name or args.domain)[0].upper(),
        "description": args.description or f"{args.name or args.domain}.",
        "deploy_user": "deploy-" + args.domain.replace(".", "-"),
        "redirect_name": redirects[0] if redirects else "",
        "names": " ".join(names),
        "launch": "" if args.no_launch_tasks else "yes",
        "automated": "yes" if args.no_launch_tasks else "",
        "redirect_aliases": " ".join(redirects[1:]),
        "domains": " ".join(domains),
        "aliases": ", ".join(f"`{d}`" for d in args.alias),
        "site_root": site_root,
        "in_folder": "yes" if in_folder else "",
        "at_root": "" if in_folder else "yes",
        "site_path": f"{site_root}/" if in_folder else "",
        "year": str(datetime.date.today().year),
    }


def plan(repo: Path, values: dict[str, str]) -> list[tuple[Path, Path | None, str]]:
    """List (destination, template file or None, rendered text)."""
    site = repo if values["site_root"] == "." else repo / values["site_root"]
    out: list[tuple[Path, Path | None, str]] = []
    for part, root in (("repo", repo), ("site", site)):
        base = TEMPLATE / part
        for src in sorted(p for p in base.rglob("*") if p.is_file()):
            rel = render(src.relative_to(base).as_posix(), values, str(src))
            out.append((root / rel, src, render(src.read_text(encoding="utf-8"), values, str(src))))
    out.append((site / "AGENTS.md", SHARED_AGENTS, SHARED_AGENTS.read_text(encoding="utf-8")))
    out.append((site / "CLAUDE.md", None, "@AGENTS.md\n"))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("repo", type=Path, help="the site repo's folder (created if missing)")
    ap.add_argument("--domain", required=True, help="the site's main domain, such as example.com")
    ap.add_argument(
        "--alias", action="append", default=[], help="another domain that redirects to the site (repeat)"
    )
    ap.add_argument("--name", help="the site's display name (default: the domain)")
    ap.add_argument("--description", help="one sentence for search results and link previews")
    ap.add_argument(
        "--canonical",
        choices=("www", "apex"),
        default="www",
        help="serve the site at www.<domain> (default) or at <domain>",
    )
    ap.add_argument(
        "--site-root", default=".", help="folder of the repo that holds the site (default: the repo root)"
    )
    ap.add_argument(
        "--skip-existing", action="store_true", help="keep files that already exist instead of stopping"
    )
    ap.add_argument("--no-www", action="append", default=[], metavar="DOMAIN", help="omit www for this domain")
    ap.add_argument("--no-launch-tasks", action="store_true", help="keep only content and HSTS tasks")
    ap.add_argument("--dry-run", action="store_true", help="list the files without writing them")
    args = ap.parse_args()
    args.domain = args.domain.lower()
    args.alias = [a.lower() for a in args.alias]

    values = site_values(args)
    files = plan(args.repo, values)
    existing = [dest for dest, _, _ in files if dest.exists()]
    if existing and not args.skip_existing:
        print("These files exist already; nothing was written (--skip-existing keeps them):", file=sys.stderr)
        for dest in existing:
            print(f"  {dest}", file=sys.stderr)
        return 1
    for dest, _, text in files:
        state = "keep" if dest in existing else ("would write" if args.dry_run else "write")
        print(f"{state:12} {dest}")
        if state == "write":
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(text.encode("utf-8"))
    if not args.dry_run and not args.no_launch_tasks:
        print(
            f'\nNext: the [Sprint] Launch tasks in {values["site_path"]}TASKS.md, and the "This server"'
            " section of AGENTS.md, which the server's operator fills in."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
