"""Parse a non-secret site inventory with source locations."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

DEFAULT = "/etc/site-hosting/sites.yaml"
DOMAIN = r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
SSH_NAME = r"[a-zA-Z0-9_][a-zA-Z0-9_.@-]*"


class Fields(dict):
    def __init__(self, loader, node):
        super().__init__()
        self.line = node.start_mark.line + 1
        self.lines = {}
        for key, value in node.value:
            name = loader.construct_object(key)
            if not isinstance(name, str) or name in self:
                raise ValueError(f"line {key.start_mark.line + 1}: invalid or repeated field {name!r}")
            self.lines[name] = key.start_mark.line + 1
            self[name] = loader.construct_object(value, deep=True)

    def fail(self, key, why="invalid value"):
        raise ValueError(f"line {self.lines.get(key, self.line)}: {key}: {why}")

    def validate(self, allowed, required=""):
        for key in self:
            if key not in allowed.split():
                self.fail(key, "unknown field")
            if key not in ("domains", "server", "site", "www") and (
                not isinstance(self[key], str) or not self[key].strip() or not self[key].isprintable()
            ):
                self.fail(key)
        for key in required.split():
            if key not in self:
                self.fail(key, "required")


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor("tag:yaml.org,2002:map", lambda loader, node: Fields(loader, node))


@dataclass
class Domain:
    name: str
    www: bool
    site: dict
    alias_of: str | None
    tls_mode: str | None
    dns_provider: str | None

    @property
    def names(self):
        return [self.name, "www." + self.name] if self.www else [self.name]

    @property
    def canonical(self):
        return self.names[-1] if self.site.get("canonical", "www") == "www" else self.name

    def edge(self):
        return dict(main=self.name, sans=self.names[1:], tls_mode=self.tls_mode, dns_provider=self.dns_provider)


@dataclass
class Inventory:
    server: dict
    domains: dict[str, Domain]
    raw: str

    def primary(self, name):
        if name not in self.domains:
            raise ValueError(f"unknown domain: {name}")
        return self.domains[self.domains[name].alias_of or name]

    def group(self, domain):
        return [domain] + [d for d in self.domains.values() if d.alias_of == domain.name]

    def selected(self, names):
        seen = set()
        for name in names or self.domains:
            domain = self.primary(name)
            if domain.name not in seen:
                yield domain
                seen.add(domain.name)


def parse(raw: str) -> Inventory:
    try:
        data = yaml.load(raw, Loader=Loader)
    except yaml.YAMLError as error:
        raise ValueError(str(error)) from error
    if not isinstance(data, Fields):
        raise ValueError("line 1: expected server and domains")
    data.validate("server domains", "server domains")
    server = data["server"]
    if not isinstance(server, Fields):
        data.fail("server")
    server.validate("host ssh directory edge_dir", "host")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", server["host"]):
        server.fail("host")
    server.setdefault("ssh", server["host"])
    if not re.fullmatch(SSH_NAME, server["ssh"]):
        server.fail("ssh")
    server.setdefault("directory", "/opt/site-hosting")
    server.setdefault("edge_dir", "~/site-edge")
    if not re.fullmatch(r"(/[a-zA-Z0-9._-]+)+", server["directory"]) or ".." in server["directory"].split("/"):
        server.fail("directory")
    if not isinstance(data["domains"], list) or not data["domains"]:
        data.fail("domains", "expected a nonempty list")
    domains: dict[str, Domain] = {}
    used: set[str] = set()
    for row in data["domains"]:
        if not isinstance(row, Fields):
            data.fail("domains", "expected a mapping per domain")
        row.validate("name www site tls_mode dns_provider alias_of", "name")
        if not re.fullmatch(DOMAIN, row["name"]):
            row.fail("name", "malformed domain")
        if not isinstance(row.get("www", True), bool):
            row.fail("www")
        if row.get("tls_mode", "http-01") not in ("http-01", "dns-01-wildcard"):
            row.fail("tls_mode")
        if not re.fullmatch(r"[a-z0-9_-]+", row.get("dns_provider", "default")):
            row.fail("dns_provider")
        if "site" in row:
            site = row["site"]
            if not isinstance(site, Fields) or "alias_of" in row:
                row.fail("site", "expected a site on a primary domain")
            site.validate("name repo path canonical conf_command", "name repo")
            if not re.fullmatch(r"[\w-]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", site["repo"], re.ASCII):
                site.fail("repo", "expected owner/repo")
            path = site.setdefault("path", ".")
            if path != "." and not re.fullmatch(r"[\w-][\w.-]*(/[\w-][\w.-]*)*", path, re.ASCII):
                site.fail("path")
            if site.setdefault("canonical", "www" if row.get("www", True) else "apex") not in ("www", "apex") or (
                not row.get("www", True) and site["canonical"] != "apex"
            ):
                site.fail("canonical")
        d = Domain(
            row["name"],
            row.get("www", True),
            row.get("site", {}),
            row.get("alias_of"),
            row.get("tls_mode"),
            row.get("dns_provider"),
        )
        if used.intersection(d.names):
            row.fail("name", "duplicate hostname")
        domains[d.name] = d
        used.update(d.names)
    for row in data["domains"]:
        alias = row.get("alias_of")
        if alias and (alias not in domains or domains[alias].alias_of):
            row.fail("alias_of", "expected a primary domain in this list")
    return Inventory(server, domains, raw)


def load(path: str) -> Inventory:
    return parse(sys.stdin.read() if path == "-" else Path(path).read_text("utf-8"))
