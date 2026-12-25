"""Read-only HTTPS and server checks."""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from . import resource
from .sites import Domain, Inventory

AREAS = ("cert", "names", "headers", "vhost", "deploy")
SHARED = Path("/etc/apache2/site-hosting/static-site.conf")
APACHE = Path("/etc/apache2")


@dataclass
class Result:
    domain: str
    area: str
    code: int
    message: str
    fix: str = ""


def request(name):
    connection = http.client.HTTPSConnection(name, timeout=10, context=ssl.create_default_context())
    try:
        connection.connect()
        cert = connection.sock.getpeercert()
        remaining = (ssl.cert_time_to_seconds(str((cert or {})["notAfter"])) - time.time()) // 86400
        connection.request("GET", "/", headers={"Accept-Encoding": "identity"})
        response = connection.getresponse()
        return int(remaining), response.status, response.headers, response.read()
    finally:
        connection.close()


def network(domain: Domain, inventory: Inventory, areas):
    names = [name for member in inventory.group(domain) for name in member.names]
    for name in names:
        try:
            days, status, headers, body = request(name)
        except (OSError, http.client.HTTPException) as error:
            mismatch = isinstance(error, (ssl.SSLCertVerificationError, socket.gaierror))
            for area in areas:
                if area in ("cert", "names") or (area == "headers" and name == domain.canonical):
                    yield Result(
                        name, area, 1 if mismatch else 2, str(error), "check DNS and run site-hosting edge diff"
                    )
            continue
        if "cert" in areas:
            yield Result(
                name,
                "cert",
                int(days < 14),
                f"{days} days left",
                "docker compose logs traefik" if days < 14 else "",
            )
        if not {"names", "headers"}.intersection(areas):
            continue
        parked = "X-Site-Hosting-Parking" in headers
        canonical = name == domain.canonical
        redirect = f"https://{domain.canonical}/"
        correct = status == 200 if canonical else status == 301 and headers.get("Location") == redirect
        if "names" in areas:
            missing = parked or not domain.site and not correct
            msg = "no site yet" if missing else f"{status} {headers.get('Location', '')}".strip()
            failed = bool(domain.site) and (parked or not correct)
            yield Result(
                name, "names", int(failed), msg, f"site-hosting apply-conf {domain.name}" if failed else ""
            )
        if "headers" in areas and canonical:
            if parked or not domain.site:
                yield Result(
                    name,
                    "headers",
                    int(bool(domain.site)),
                    "no site yet",
                    f"site-hosting add {domain.name}" if domain.site else "",
                )
                continue
            problems = []
            for field, value in (
                ("X-Content-Type-Options", "nosniff"),
                ("Referrer-Policy", "strict-origin-when-cross-origin"),
            ):
                if headers.get(field) != value:
                    problems.append(field)
            if not re.search(r"(?i)\bmax-age=[1-9]\d*", headers.get("Strict-Transport-Security", "")):
                problems.append("Strict-Transport-Security")
            if not re.search(r"(?i)\b(no-cache|no-store|max-age=0)\b", headers.get("Cache-Control", "")):
                problems.append("Cache-Control")
            csp = headers.get("Content-Security-Policy", "")
            if not csp:
                problems.append("Content-Security-Policy")
            msg = ", ".join(problems) or "OK"
            if csp and ("default-src 'none'" not in csp or "script-src" in csp or "unsafe-" in csp):
                msg += f" (custom CSP: {csp})"
            yield Result(
                name,
                "headers",
                int(bool(problems)),
                msg,
                f"site-hosting apply-conf {domain.name}" if problems else "",
            )


def privileged():
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return []
    if shutil.which("sudo") and not subprocess.run(["sudo", "-n", "true"], stderr=subprocess.DEVNULL).returncode:
        return ["sudo", "-n"]
    return None


def deployed(domain: Domain, relative: str, prefix):
    # Never follow a deploy-controlled symlink as root.
    user = "deploy-" + domain.name.replace(".", "-")
    path = Path("/var/www") / domain.name / relative
    result = subprocess.run([*prefix, "runuser", "-u", user, "--", "cat", "--", path], capture_output=True)
    if result.returncode:
        raise FileNotFoundError(f"cannot read {path} as {user}")
    return result.stdout


def conf_current(domain, prefix):
    name = domain.name + ".conf"
    installed = APACHE / "sites-available" / name
    enabled = APACHE / "sites-enabled" / name
    return (
        installed.is_file()
        and not installed.is_symlink()
        and enabled.resolve() == installed
        and installed.read_bytes() == deployed(domain, name, prefix)
    )


def local(domain, area, prefix):
    if not domain.site:
        return Result(domain.name, area, 0, "no site yet")
    if prefix is None:
        return Result(domain.name, area, 2, "skipped (no sudo)", "sudo -v")
    fix = domain.site.get("conf_command") or f"site-hosting apply-conf {domain.name}"
    try:
        if area == "vhost":
            ok = conf_current(domain, prefix)
            if (
                not SHARED.is_file()
                or SHARED.is_symlink()
                or SHARED.read_bytes() != resource("apache/static-site.conf").read_bytes()
            ):
                return Result(
                    domain.name, area, 1, "shared conf missing or different", "site-hosting apply-conf --shared"
                )
            return Result(
                domain.name, area, int(not ok), "OK" if ok else "different or disabled", "" if ok else fix
            )
        fix = f"gh workflow run deploy.yml -R {domain.site['repo']} --ref main"
        stamp = json.loads(deployed(domain, "DEPLOY.json", prefix))
        if not isinstance(stamp, dict) or not stamp.get("sha") or not stamp.get("time"):
            raise ValueError("invalid deploy stamp")
        _, status, headers, body = request(domain.canonical)
        ok = status == 200 and body == deployed(domain, "html/index.html", prefix)
        msg = f"{stamp['sha']} {stamp['time']}" + ("" if ok else " home page differs")
        return Result(domain.name, area, int(not ok), msg, "" if ok else fix)
    except (FileNotFoundError, ValueError) as error:
        return Result(domain.name, area, 1, str(error), fix)
    except (OSError, http.client.HTTPException) as error:
        return Result(domain.name, area, 2, str(error), fix)


def check(inventory, names, only=None, as_json=False):
    areas = only.split(",") if only else AREAS
    if set(areas) - set(AREAS):
        raise ValueError("choose from " + ",".join(AREAS))
    results = []
    local_areas = [a for a in areas if a in ("vhost", "deploy")]
    prefix = privileged() if local_areas else None
    for domain in inventory.selected(names):
        if len(local_areas) != len(areas):
            results.extend(network(domain, inventory, areas))
        for area in local_areas:
            results.append(local(domain, area, prefix))
    if as_json:
        print(json.dumps([asdict(r) for r in results]))
    else:
        for r in results:
            print(f"{r.domain} {r.area} {['ok', 'diff', 'error'][r.code]} {r.message} {r.fix}".rstrip())
    return max((r.code for r in results), default=0)
