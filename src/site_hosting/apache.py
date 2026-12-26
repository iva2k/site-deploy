"""Manage Apache's loopback port, neutral default vhost and status policy."""

import difflib
import hashlib
import http.client
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

from .checks import APACHE
from .sites import load

PARK = APACHE / "sites-available/000-parking.conf"
LINK = APACHE / "sites-enabled/000-parking.conf"
PAGE = Path("/var/www/site-hosting-parking/index.html")
PORTS = APACHE / "ports.conf"
STATUS = APACHE / "mods-available/status.conf"
KEPT = 3  # exit code: nothing to do except files the operator changed, which stay


def stock(path):
    """Whether a file is still the one its Debian package installed."""
    if not shutil.which("dpkg-query"):
        return False
    listed = subprocess.run(
        ["dpkg-query", "-W", "-f=${Conffiles}\n", "apache2"], capture_output=True, text=True
    ).stdout
    return f"{path} {hashlib.md5(path.read_bytes()).hexdigest()}" in (line.strip() for line in listed.splitlines())


def settings(port, page):
    ports = PORTS.read_text()
    ports = re.sub(r"(?im)^(\s*Listen\s+(?:\S+:)?80(?:\s+http)?[ \t]*)$", r"# \1", ports)
    # A second Listen on the same port fails, so look in every file that may hold one.
    enabled = [*APACHE.glob("conf-enabled/*.conf"), *APACHE.glob("sites-enabled/*")]
    texts = [ports, *(path.read_text("utf-8", "replace") for path in enabled if path.is_file())]
    found = re.findall(rf"(?im)^\s*Listen\s+((?:\S+:)?{port})(?:\s|$)", "\n".join(texts))
    if not found:
        ports += f"\nListen 127.0.0.1:{port}\n"
    elif f"127.0.0.1:{port}" not in found:
        print(f"Keeping Listen {', '.join(found)}, which other hosts may reach. The edge needs 127.0.0.1:{port}")
    return {
        PORTS: ports,
        STATUS: "# Keep mod_status available without a public handler.\nExtendedStatus On\n",
        PAGE: page.read_text("utf-8")
        if page
        else "<!doctype html><title>Site pending</title><p>Site pending</p>\n",
        PARK: f"""<VirtualHost *:{port}>
    ServerName parking.invalid
    DocumentRoot {PAGE.parent}
    <Directory {PAGE.parent}>
        Options None
        AllowOverride None
        Require all granted
    </Directory>
    Header always set X-Site-Hosting-Parking "1"
    Header always set Cache-Control "no-store"
    Header always set X-Robots-Tag "noindex, nofollow"
</VirtualHost>
""",
    }


def install(options):
    desired = settings(options.port, options.page)
    changed = {}
    skipped = False
    for path, text in desired.items():
        if path.is_symlink():
            raise ValueError(f"refusing to replace symlink {path}")
        old = path.read_text("utf-8") if path.exists() else None
        if old == text:
            continue
        if path == PAGE and old is not None and not options.page:
            continue  # the operator's own parking page
        print(
            "".join(
                difflib.unified_diff((old or "").splitlines(True), text.splitlines(True), str(path), "proposed")
            )
        )
        if old is not None and path != PORTS and not options.reinstall and not stock(path):
            print(f"Keeping {path}. Review and use --reinstall to replace.")
            skipped = True
        else:
            changed[path] = text
    link = LINK.resolve() != PARK
    if link and (LINK.exists() or LINK.is_symlink()):
        raise ValueError("unexpected parking link: " + str(LINK))
    if link:
        print("Enable", PARK)
    if options.action == "status":
        return 1 if link or changed else KEPT * skipped
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise ValueError("run sudo site-hosting apache install")
    backups: dict[Path, Path | None] = {}
    default = APACHE / "sites-enabled/000-default.conf"
    disabled = None
    restarted = False
    try:
        if (
            default.is_symlink()
            and default.resolve() == APACHE / "sites-available/000-default.conf"
            and "<VirtualHost *:80>" in default.read_text()
        ):
            disabled = os.readlink(default)
            print("Disabling the default port 80 vhost")
            default.unlink()
        for path, text in changed.items():
            path.parent.mkdir(exist_ok=True)
            backup = None
            if path.exists():
                backup = path.with_name(path.name + ".bak-" + str(time.time_ns()))
                shutil.copy2(path, backup)
            backups[path] = backup
            path.write_bytes(text.encode())
            path.chmod(0o644)
        if link:
            LINK.symlink_to(PARK)
        if link or changed or options.restart or disabled:
            subprocess.run(["apache2ctl", "configtest"], check=True)
            restarted = True
            subprocess.run(
                ["systemctl", "restart" if options.restart or PORTS in changed else "reload", "apache2"],
                check=True,
            )
    except BaseException:
        if disabled and not default.exists():
            default.symlink_to(disabled)
        if link and LINK.is_symlink():
            LINK.unlink()
        for path, backup in backups.items():
            if backup:
                shutil.copy2(backup, path)
            else:
                path.unlink(missing_ok=True)
        if restarted:  # a failed restart leaves Apache stopped
            subprocess.run(["systemctl", "restart", "apache2"])
        raise
    return KEPT * skipped


def test(options):
    inventory = load(options.config)
    subprocess.run(["apache2ctl", "configtest"], check=True)
    problems = []
    hosts = {"unassigned.invalid": None}
    for d in inventory.domains.values():
        for name in d.names:
            main = inventory.primary(d.name)
            hosts[name] = main.canonical if main.site else None
    for name, canonical in hosts.items():
        for url in ("/", "/server-status"):
            conn = http.client.HTTPConnection("127.0.0.1", options.port, timeout=5)
            try:
                conn.request("GET", url, headers={"Host": name})
                response = conn.getresponse()
                parked = response.getheader("X-Site-Hosting-Parking")
                if url != "/":
                    ok = response.status != 200
                elif not canonical:
                    ok = bool(parked) and response.status == 200
                elif name == canonical:
                    ok = not parked and response.status == 200
                else:
                    ok = response.status == 301 and response.getheader("Location") == f"https://{canonical}/"
                if not ok:
                    problems.append(f"{name}{url} HTTP {response.status}")
            finally:
                conn.close()
    output = subprocess.check_output(["apache2ctl", "-S"], text=True, stderr=subprocess.STDOUT)
    for port in set(re.findall(r"(?:\*:|port )(\d+)\b", output)):
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=2):
                pass
        except OSError:
            problems.append("no listener on " + port)
    for message in problems:
        print(message)
    return int(bool(problems))


def manage(options):
    if not 1 <= options.port <= 65535:
        raise ValueError("invalid Apache port")
    return test(options) if options.action == "test" else install(options)
