#!/usr/bin/env python3
# edge/deploy.py
"""Deploy the LAN edge Traefik stack to a remote server over SSH.

Interviews the operator for site-specific values (ACME email, public
hostnames, LAN target URLs), assembles the edge/ files in memory,
and pushes them to the server inside a single ssh+bash session that
also runs ``docker compose up -d`` and post-launch checks. One auth
attempt for the whole deploy keeps fail2ban / sshguard happy on
aggressive servers.

Tooling discovery: the script needs only ``ssh`` (and optionally
``sshpass`` for one-prompt password auth). On Windows, MSYS2 / Cygwin /
Git-Bash all ship ``rsync`` alongside their own ssh, so finding "ssh
next to rsync" reliably picks the toolchain-correct ssh instead of
whatever's first on PATH (which on Windows is often the broken native
OpenSSH). ``rsync`` itself isn't used for file transfer - files are
base64-encoded into the bash script and decoded on the remote.

SSH connection multiplexing: a master connection is opened up front
(``ssh -M -f -N``, one password / 2FA prompt), verified with
``ssh -O check``, then reused for follow-up commands (the optional log
tail). The master is torn down on exit. On Windows, direct slave
attach is unreliable, so the deploy bundles all remote work into one
ssh call regardless. For zero prompts on any platform, use ssh-agent +
public-key auth.

Usage:
    python deploy.py user@edge-host
    python deploy.py user@edge-host --remote-dir '~/site-edge' --no-up  # quote ~ for the server
    python deploy.py edge-host -i ~/.ssh/id_ed25519 -p 2222
    python deploy.py edge-host --reuse                 # keep remote .env / routes.yml
    python deploy.py edge-host --no-multiplex          # one prompt per command
    python deploy.py edge-host --config ../other/config.yaml --env-file /tmp/edge.env
    python deploy.py edge-host --config config.yaml --render-only out/   # write files locally, no SSH
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import getpass
import ipaddress
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent

DESCRIPTION = (__doc__ or "Deploy the LAN edge Traefik stack.").splitlines()[0]

# Common ssh options applied to master + every slave invocation.
# ConnectTimeout caps a stalled handshake at 30 s instead of the OS
# default (~130 s on Linux); short enough to reject ISP-level outages
# quickly, long enough to tolerate a slow link.
DEFAULT_SSH_OPTS: list[str] = [
    "-o",
    "StrictHostKeyChecking=accept-new",
    "-o",
    "ConnectTimeout=30",
]

# On Windows, MSYS2 / Cygwin AF_UNIX socket emulation makes slave-attach
# unreliable for exec sessions (`mux_client_request_session: read from
# master failed: Connection reset by peer`). The master itself works, and
# rsync's `-O proxy` stdio-tunnel mode also works, but `ssh -o ControlPath
# = host cmd` falls back to a fresh connection and re-prompts. Skipping
# the ControlPath on those slaves avoids the wasted "try then fall back"
# round trip without losing functionality.
WIN_DIRECT_SLAVE_UNRELIABLE = platform.system() == "Windows"

DOCKER_INSTALL_HELP = """\
Docker or the docker compose plugin is missing on the remote host.

Recommended (works on any Linux - adds Docker's official apt/dnf repo and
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
- not in your distro's repos. Either:
  (a) use the get.docker.com one-liner above (simplest), or
  (b) install docker-compose-v2 from your distro (Ubuntu 22.04+ / Debian 12+), or
  (c) follow the manual repo steps at https://docs.docker.com/engine/install/

Reference: https://docs.docker.com/engine/install/
"""

PORT_CONFLICT_HELP = """\
  Free :80 and :443 before re-running. Without sudo, listener process
  names may show as 'unknown' / 'probable'; for full detail run on the
  remote:

      sudo ss -tlnp 'sport = :80 or sport = :443'
"""

APACHE_REMEDIATION = """\
  Apache detected on a port Traefik needs. Two options:

  1. Coexist behind Traefik (recommended - keeps existing vhosts, lets
     Traefik handle TLS for everything):

       sudo $EDITOR /etc/apache2/ports.conf
         # replace  'Listen 80'   with  'Listen 127.0.0.1:8080'
         # remove   'Listen 443'  (Traefik handles TLS now)
       sudo a2dissite default-ssl                  # turn off Apache :443 vhost
       # edit your existing vhosts: change <VirtualHost *:80>  ->  <VirtualHost *:8080>
       sudo apachectl configtest && sudo systemctl reload apache2

     Then uncomment the `lamp` router and service in
     edge/dynamic/routes.yml so Traefik routes the bare domain to
     Apache (see the README's "Coexistence Option 2" section).

  2. Stop Apache entirely (if it's no longer serving anything you need):

       sudo systemctl stop apache2
       sudo systemctl disable apache2
"""

NGINX_REMEDIATION = """\
  nginx detected on a port Traefik needs. Either stop it:

      sudo systemctl stop nginx && sudo systemctl disable nginx

  …or move it to an internal port and proxy through Traefik (same shape
  as the Apache pattern: change 'listen 80;' to 'listen 127.0.0.1:8080;'
  in your vhosts, drop the 'listen 443 ssl;' lines, then add a Traefik
  router for the bare domain pointing at 127.0.0.1:8080).
"""

DOCKER_ACCESS_HELP = """\
  Docker is installed on the remote, but the SSH user cannot access the
  daemon socket /var/run/docker.sock.

  Most common cause: the user is not in the 'docker' group. Fix on the
  remote host:

      sudo usermod -aG docker $USER
      # then log out and reconnect (or run 'newgrp docker' in the current
      # shell) so the new group membership takes effect.

  Verify:

      ssh <user>@<host> docker ps    # should succeed without sudo

  If 'docker info' instead reports 'Cannot connect to the Docker daemon',
  the service is stopped - start it with:

      sudo systemctl enable --now docker
"""

KVM_INFO = """\
  KVM is not available on the remote host (/dev/kvm missing or not accessible).

  Plain Docker (containers via namespaces / cgroups) works fine without KVM.
  KVM is needed for: Docker Desktop on Linux, firecracker / kata-containers,
  nested VMs, and any workload that boots a real VM inside a container.

  If you need it, on the remote host:

    1. Verify CPU virtualization is enabled in BIOS/UEFI.
    2. Check CPU support:    grep -cE '(vmx|svm)' /proc/cpuinfo    # nonzero = ok
    3. Install qemu-kvm:     sudo apt-get install -y qemu-kvm libvirt-daemon-system
    4. Add user to kvm:      sudo usermod -aG kvm,libvirt $USER    # log out / back in
    5. Reboot or modprobe kvm-intel / kvm-amd
"""


@dataclass
class SshTools:
    """Discovered local toolchain.

    ``sshpass`` may be None. ``ssh`` is chosen from PATH (or near
    ``rsync`` on Windows where MSYS2 / Cygwin / Git-Bash bundle their
    own ssh next to rsync - taking ssh from there avoids the broken
    Windows-native OpenSSH). ``sshpass`` is searched the same way;
    when present and password auth is needed, every ssh invocation is
    prefixed with ``sshpass -f <pwd_file>`` so the user is prompted
    for the password exactly once.
    """

    ssh: str
    sshpass: str | None


def to_msys_path(p: str) -> str:
    r"""Convert a Windows-style path to MSYS / Cygwin ``/c/...`` form.

    rsync and scp built for MSYS2 / Cygwin / Git-Bash on Windows treat
    the first ``:`` in a positional argument as the ``host:path``
    separator. So ``C:\Users\foo`` becomes ``host=C path=\Users\foo``,
    which rsync then rejects as "source and destination cannot both be
    remote" when the other arg is a real ``user@host:path`` remote.

    The MSYS canonical form ``/c/Users/foo`` has no ``:`` and is treated
    as a local path. This function converts a Windows-style path to
    that form; on non-Windows or for paths without a drive letter, it
    only normalizes backslashes to forward slashes (also safe for the
    MSYS toolchain, which prefers ``/`` separators).
    """
    if os.name != "nt":
        return p
    if len(p) >= 2 and p[1] == ":" and p[0].isalpha():
        drive = p[0].lower()
        rest = p[2:].replace("\\", "/")
        if not rest.startswith("/"):
            rest = "/" + rest
        return f"/{drive}{rest}"
    return p.replace("\\", "/")


def load_config(path: Path) -> dict:
    """Load a deploy config file.

    Format chosen by file extension:

    * ``.toml``  - stdlib ``tomllib`` (Python 3.11+).
    * ``.json``  - stdlib ``json``.
    * ``.yaml`` / ``.yml`` - requires PyYAML (``pip install pyyaml``); raises
      ``SystemExit`` with an actionable error if it's missing, since the
      project as a whole is otherwise stdlib-only.

    The schema is documented in the README "TLS / Let's Encrypt" section
    and read back by ``apply_config()``. This function only loads the
    file - validation happens at point of use.

    Returns the parsed top-level mapping. Raises SystemExit on parse
    error or unsupported format.
    """
    if not path.exists():
        raise SystemExit(f"Config file not found: {path}")
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix == ".toml":
        try:
            import tomllib  # type: ignore[import-not-found]  # pylint: disable=import-outside-toplevel
        except ImportError:
            raise SystemExit("TOML config requires Python 3.11+ (stdlib tomllib).") from None
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise SystemExit(f"TOML parse error in {path}: {e}") from None
    if suffix == ".json":
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise SystemExit(f"JSON parse error in {path}: {e}") from None
    if suffix in (".yaml", ".yml"):
        try:
            import yaml  # pylint: disable=import-outside-toplevel
        except ImportError:
            # Print the actual interpreter so the user can install into the
            # right one. On Windows MSYS2 the shebang `python3` resolves to
            # /usr/bin/python3.exe, which often differs from the `python`
            # that `pip install pyyaml` targeted.
            raise SystemExit(
                "YAML config requires PyYAML, and it isn't installed for the\n"
                "interpreter running deploy.py:\n\n"
                f"  {sys.executable}\n\n"
                "Install it for that interpreter:\n\n"
                f'  "{sys.executable}" -m pip install pyyaml\n\n'
                "Or invoke deploy.py via a different interpreter (e.g. one in your\n"
                "conda env where pyyaml is already installed):\n\n"
                "  python edge/deploy.py ...\n\n"
                "Or rewrite the config as TOML / JSON - the schema is identical and\n"
                "both formats work with stdlib alone."
            ) from None
        try:
            return yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise SystemExit(f"YAML parse error in {path}: {e}") from None
    raise SystemExit(f"Unsupported config format '{suffix}' (use .toml / .json / .yaml).")


def config_get(config: dict, path: str, default: Any = None) -> Any:
    """Look up a nested value in a config dict by dotted path.

    ``config_get(cfg, "apache.url")`` returns ``cfg["apache"]["url"]`` if both
    keys exist, else ``default``. Empty strings count as "absent" too - the
    interview should still prompt for a blank field rather than treat it as
    "no this is intentionally empty". Use ``"-"`` in the config (or in
    interactive input) to mean "deliberately blank" where that semantically
    matters (currently only the apache-domains "any host" override).

    Return type is ``Any`` so callers can pipe the result straight into
    typed functions (``normalize_url(str)``, ``render_routes(... str ...)``)
    without per-call casts. Caller is responsible for the eventual shape
    (``apache.domains`` is a list, ``apache.url`` is a str, etc.); a
    YAML/TOML schema mismatch surfaces as a runtime error in the
    consuming function.
    """
    cur: Any = config
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    if cur == "":
        return default
    return cur


def normalize_apache_domains_config(raw) -> list[dict]:
    """Normalize the apache.domains config into a uniform structure.

    Accepts both shorthand and full forms:

      domains:
        - example.com                            # shorthand string
        - main: otherdomain.com                  # full form
          sans: [www.otherdomain.com]
          tls_mode: dns-01-wildcard              # optional per-domain override
          dns_provider: cloudflare               # required iff tls_mode == dns-01-wildcard

    Returns a list of dicts, each with ``main`` (str), ``sans`` (list[str]),
    and optional ``tls_mode`` / ``dns_provider`` (str | None). Shorthand
    strings get an auto-derived ``www.<main>`` SAN and inherit the global
    tls_mode. Empty / missing input returns an empty list (= "any host"
    catch-all without cert provisioning).

    Per-entry ``tls_mode`` / ``dns_provider`` overrides the global
    ``acme.tls_mode`` / ``acme.dns_provider``. This lets you mix providers
    (e.g. example.com via Namecheap DNS-01, mydomain.com via Cloudflare
    DNS-01, otherdomain.com via HTTP-01) in one deploy.
    """
    if not raw:
        return []
    if not isinstance(raw, list):
        raise SystemExit("apache.domains must be a list.")
    out: list[dict] = []
    for entry in raw:
        if isinstance(entry, str):
            d = entry.strip()
            if not d:
                continue
            out.append({"main": d, "sans": [f"www.{d}"], "tls_mode": None, "dns_provider": None})
            continue
        if not isinstance(entry, dict) or "main" not in entry:
            raise SystemExit(f"apache.domains entry must be a string or {{main, sans?}} dict; got {entry!r}")
        main = str(entry["main"]).strip()
        if not main:
            raise SystemExit("apache.domains entry has empty main.")
        sans = entry.get("sans") or []
        if isinstance(sans, str):
            sans = [sans]
        sans_clean = [str(s).strip() for s in sans if str(s).strip()]
        tls_mode = entry.get("tls_mode")
        if tls_mode is not None:
            tls_mode = str(tls_mode).strip().lower() or None
            if tls_mode not in (None, "http-01", "dns-01-wildcard"):
                raise SystemExit(
                    f"apache.domains[{main}].tls_mode must be 'http-01' or 'dns-01-wildcard'; got {tls_mode!r}"
                )
        dns_provider = entry.get("dns_provider")
        if dns_provider is not None:
            dns_provider = str(dns_provider).strip() or None
        out.append({"main": main, "sans": sans_clean, "tls_mode": tls_mode, "dns_provider": dns_provider})
    return out


def resolver_name(tls_mode: str, dns_provider: str | None) -> str:
    """Build the Traefik cert-resolver name for a given (tls_mode, dns_provider) pair.

    Each distinct combination becomes its own resolver in docker-compose.yml
    so routers can pick which one provisions their certs. Names are
    derived deterministically so the same config always produces the
    same resolver names (and the same on-disk acme-<name>.json files):

      ("http-01", None)            -> "le-http"
      ("dns-01-wildcard", "cloudflare") -> "le-dns-cloudflare"
      ("dns-01-wildcard", "namecheap")  -> "le-dns-namecheap"

    DNS provider names are slugified: lowercase, non-alphanumeric runs
    collapse to a single ``-``. Lego provider names are well-behaved
    already (``cloudflare``, ``route53``, ``gandiv5``) but slugifying
    keeps things robust against typos like ``Cloud Flare``.
    """
    tls_mode = (tls_mode or "").strip().lower()
    if tls_mode == "http-01":
        return "le-http"
    if tls_mode == "dns-01-wildcard":
        if not dns_provider:
            raise SystemExit(
                "tls_mode=dns-01-wildcard requires a dns_provider. "
                "Common values: cloudflare, route53, digitalocean, desec, "
                "hetzner, namecheap. See https://go-acme.github.io/lego/dns/ "
                "for the full list."
            )
        slug = re.sub(r"[^a-z0-9]+", "-", dns_provider.strip().lower()).strip("-")
        if not slug:
            raise SystemExit(f"dns_provider {dns_provider!r} slugifies to empty.")
        return f"le-dns-{slug}"
    raise SystemExit(f"Unsupported tls_mode {tls_mode!r}. Use http-01 or dns-01-wildcard.")


def effective_tls_for_entry(entry, default_tls_mode: str, default_dns_provider: str | None) -> tuple[str, str | None]:
    """Resolve a domain entry's effective (tls_mode, dns_provider).

    Per-entry override wins; otherwise inherits the global defaults from
    ``acme.tls_mode`` / ``acme.dns_provider``. Bare-string entries (from
    the interactive prompt) always inherit the global defaults.

    Returns ``(tls_mode, dns_provider)``. The provider is ``None`` for
    HTTP-01 (it's unused). For DNS-01 it must be set; an unset provider
    when one is required raises in ``resolver_name``.
    """
    if isinstance(entry, dict):
        tm = entry.get("tls_mode") or default_tls_mode
        dp = entry.get("dns_provider") or (default_dns_provider if tm == "dns-01-wildcard" else None)
        return (tm, dp if tm == "dns-01-wildcard" else None)
    return (default_tls_mode, default_dns_provider if default_tls_mode == "dns-01-wildcard" else None)


def collect_resolvers(specs: list[tuple[str, str | None]]) -> dict[str, tuple[str, str | None]]:
    """Collect distinct cert-resolvers needed across a deploy.

    Input is a list of ``(tls_mode, dns_provider)`` tuples (one per
    domain that needs a cert: dev1, prod1, plus each apache entry).
    Output is ``{resolver_name: (tls_mode, dns_provider)}``, deduplicated
    and ordered by first appearance for stable rendering.
    """
    resolvers: dict[str, tuple[str, str | None]] = {}
    for tls_mode, dns_provider in specs:
        name = resolver_name(tls_mode, dns_provider)
        if name not in resolvers:
            resolvers[name] = (tls_mode, dns_provider)
    return resolvers


def find_app(name: str, near_dir: Path | None) -> str | None:
    """Find an executable, preferring ``near_dir`` then PATH.

    Probes a specific directory first, falls back to PATH. Tries both bare
    names and the ``.exe`` variant for Windows.
    """
    if near_dir is not None:
        for ext in ("", ".exe"):
            candidate = near_dir / (name + ext)
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return shutil.which(name)


def find_tools() -> SshTools:
    """Locate ssh + optional sshpass, preferring MSYS-toolchain-mates on Windows.

    On MSYS2 / Cygwin / Git-Bash, ``rsync`` lives next to a working ssh
    that's compatible with this script's heredoc-over-stdin approach;
    Windows-native OpenSSH (often first on PATH) breaks that with
    ``getsockname failed: Not a socket``. So if ``rsync`` is found,
    ssh is taken from the same directory; otherwise from PATH.

    Aborts the script if ssh cannot be found.
    """
    rsync = shutil.which("rsync")
    near_dir = Path(rsync).parent if rsync else None

    ssh = find_app("ssh", near_dir)
    sshpass = find_app("sshpass", near_dir)

    if not ssh:
        raise SystemExit("ssh not found on PATH; install OpenSSH client.")

    return SshTools(ssh=ssh, sshpass=sshpass)


def get_local_ip() -> str:
    """Return the LAN IP this host uses for outbound traffic, '127.0.0.1' on failure.

    Connects a UDP socket to a non-routable address and reads back what
    interface the OS picked - no packets are actually sent. Works without
    privileges on every platform.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def get_git_email() -> str | None:
    """Return ``user.email`` from git config, or None if unset / git missing."""
    try:
        result = subprocess.run(
            ["git", "config", "--get", "user.email"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return None
    email = result.stdout.strip()
    return email or None


def normalize_url(url: str) -> str:
    """Prepend ``http://`` if the input has no scheme."""
    return url if "://" in url else f"http://{url}"


def resolve_url_host(url: str) -> str:
    """Replace the hostname in a URL with its locally-resolved IP.

    The Traefik container can't always resolve mDNS / NetBIOS / LAN-only
    hostnames (containers don't share the host's resolver), so we resolve
    on the local machine - which has /etc/hosts, mDNS, and DNS - and bake
    the IP into routes.yml. ``localhost`` is special-cased to the host's
    LAN IP, since pointing Traefik at ``127.0.0.1`` would mean the
    container itself.

    Pass-through if the hostname is already an IP, missing, or fails to
    resolve (with a warning printed in the latter case).
    """
    parsed = urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        return url

    if hostname.lower() == "localhost":
        ip = get_local_ip()
        print(f"  Note: 'localhost' rewritten to {ip} (Traefik runs in a container; localhost would mean itself).")
    else:
        try:
            ipaddress.ip_address(hostname)
            return url  # already a literal IP
        except ValueError:
            pass
        try:
            ip = socket.gethostbyname(hostname)
        except OSError as e:
            print(f"  Warning: couldn't resolve '{hostname}' ({e}); leaving URL as-is.", file=sys.stderr)
            print("  The Traefik container may fail to reach this target. Use the IP if so.", file=sys.stderr)
            return url

    if ip == hostname:
        return url

    new_netloc = parsed.netloc.replace(hostname, ip, 1)
    rebuilt = parsed._replace(netloc=new_netloc).geturl()
    if rebuilt != url:
        print(f"  Resolved '{hostname}' -> {ip}")
    return rebuilt


def derive_prod1_host(dev1_host: str) -> str | None:
    """Suggest a prod1 public hostname from dev1's by swapping a leading ``dev1.``
    or ``dev.`` label for ``prod1.``.

    Returns None if no sensible swap is possible (e.g. dev1 hostname has no
    recognisable dev prefix), so the caller can fall back to no default.
    """
    for prefix in ("dev1.", "dev."):
        if dev1_host.startswith(prefix):
            return "prod1." + dev1_host[len(prefix) :]
    return None


def extract_base_domain(host: str) -> str | None:
    """Naive base-domain extractor: take the last two labels.

    ``dev1.example.com`` -> ``example.com``. Doesn't handle multi-level public
    suffixes like ``co.uk`` (would need a PSL); the user can override the
    default in the prompt if the heuristic guesses wrong.
    """
    parts = host.split(".")
    if len(parts) < 2:
        return None
    return ".".join(parts[-2:])


def extract_ssh_target_domain(ssh_target: str) -> str | None:
    """Extract a usable domain from an SSH target like ``user@host.example.com``.

    Returns the host part after stripping ``user@`` and any ``:port`` suffix,
    iff it looks like a domain (has at least one dot and isn't an IP). Returns
    None for IPs, single-label hostnames, or aliases - caller falls back to
    no default.
    """
    target = ssh_target.split("@", 1)[-1]
    target = target.split(":", 1)[0]
    try:
        ipaddress.ip_address(target)
        return None  # IP literal, not a domain
    except ValueError:
        pass
    if "." not in target:
        return None  # single label (host alias from ~/.ssh/config)
    return target


def build_apache_fallback(default_domain: str | None, default_resolver: str) -> tuple[str, str]:
    """Build the apache-default fallback router and matching middleware YAML.

    The fallback router catches any host that didn't match a more specific
    router, rewrites the Host header to ``default_domain``, and forwards
    to Apache. This lets Apache's default vhost serve requests that hit
    the IP without proper DNS (direct-IP probes, scanners with bogus Host
    headers, etc.) just like it would have before Traefik.

    The fallback's cert is served by ``default_resolver`` (typically the
    same resolver that handles ``default_domain`` in the main apache
    routers). ``tls.domains.main`` pins the cert to ``default_domain``
    so Traefik doesn't try to provision certs for whatever bogus host
    the request actually carried.

    Returns a (router_block, middleware_block) tuple of YAML snippets to
    splice into the rendered routes.yml. Both empty strings when
    ``default_domain`` is None - the markers are then replaced with empty
    output, which leaves Traefik to 404 unmatched hosts.
    """
    if not default_domain:
        return "", ""
    router_block = f"""    # ---------- apache-default: requests for hosts without specific DNS ----------
    # Rewrites Host header to '{default_domain}' so Apache serves these
    # with its default vhost. priority 1 keeps it strictly below the
    # specific apache routers (priority 2, each with a narrowed HostRegexp).
    apache-default:
      rule: "HostRegexp(`.+`)"
      priority: 1
      entryPoints:
        - websecure
      service: apache
      middlewares:
        - rewrite-default-host
      tls:
        certResolver: {default_resolver}
        domains:
          - main: '{default_domain}'"""
    middleware_block = f"""  middlewares:
    rewrite-default-host:
      headers:
        customRequestHeaders:
          Host: '{default_domain}'"""
    return router_block, middleware_block


def _hostregexp_for_bases(bases: list[str]) -> str:
    """Build a Traefik v3 HostRegexp matching ``bases`` and any subdomain depth.

    ``["example.com"]`` -> ``HostRegexp(`^(.+\\.)?example\\.com$`)`` (matches the
    bare domain and any depth of subdomain). Multiple domains are OR'd
    inside one regex. Empty list returns the wide-open ``^.+$``.
    """
    if not bases:
        return "HostRegexp(`^.+$`)"
    escaped = [re.escape(d) for d in bases]
    if len(escaped) == 1:
        return f"HostRegexp(`^(.+\\.)?{escaped[0]}$`)"
    alt = "|".join(escaped)
    return f"HostRegexp(`^(.+\\.)?({alt})$`)"


def build_apache_routers_yaml(
    domains_struct: list[dict],
    default_tls_mode: str,
    default_dns_provider: str | None,
) -> tuple[str, dict[str, tuple[str, str | None]]]:
    """Emit the apache router(s) YAML block, grouped by resolver.

    Each entry in ``domains_struct`` carries an effective (tls_mode,
    dns_provider) - either explicit override fields or inherited from
    the global defaults. Entries with the same resolver name share a
    router; entries with different resolvers get their own router each.

    Returns ``(yaml_block, resolvers_used)``:

    * ``yaml_block`` - 4-space-indented YAML containing one or more
      ``apache:``/``apache-le-...:`` router blocks.
    * ``resolvers_used`` - ``{name: (tls_mode, dns_provider)}`` of every
      resolver referenced. Caller merges this with dev1/prod1 resolvers
      before passing to ``render_compose``.

    Single-resolver case (the common one): the router is named ``apache``
    for backward-readability with old logs. Multi-resolver case: each
    router gets a stable name like ``apache-le-http`` or
    ``apache-le-dns-cloudflare`` so log grep stays meaningful.

    Empty ``domains_struct`` returns an empty string and an empty
    resolver dict - no apache router is emitted, the catch-all goes
    away (or the user can wire one manually).
    """
    if not domains_struct:
        return "", {}

    # Group by resolver. Use a list-of-pairs structure so order is
    # preserved for stable YAML output.
    groups: dict[str, list[dict]] = {}
    resolvers: dict[str, tuple[str, str | None]] = {}
    for entry in domains_struct:
        tls_mode, dns_provider = effective_tls_for_entry(entry, default_tls_mode, default_dns_provider)
        name = resolver_name(tls_mode, dns_provider)
        if name not in resolvers:
            resolvers[name] = (tls_mode, dns_provider)
            groups[name] = []
        groups[name].append(entry)

    blocks: list[str] = []
    multi = len(groups) > 1
    for name, entries in groups.items():
        bases = [e["main"] for e in entries]
        rule = _hostregexp_for_bases(bases)
        router_id = name.replace("le-", "apache-", 1) if multi else "apache"
        # tls.domains entries carry the SANs from each entry, with the
        # mode-appropriate auto-SAN (www. for http-01, *. for dns-01).
        tls_mode, _ = resolvers[name]
        domain_lines: list[str] = []
        for e in entries:
            main = e["main"]
            sans = list(e.get("sans") or [])
            if tls_mode == "dns-01-wildcard":
                wildcard = f"*.{main}"
                # *.<main> covers any single-label subdomain of <main>, so
                # any SAN of the form <label>.<main> is redundant. LE
                # rejects requests with both: "Domain name X is redundant
                # with a wildcard domain in the same request". Drop those
                # and keep deeper subdomains (foo.bar.<main>) which the
                # wildcard does NOT cover.
                suffix = f".{main}"
                sans = [
                    s
                    for s in sans
                    if not (s.endswith(suffix) and "." not in s[: -len(suffix)] and not s.startswith("*"))
                ]
                if wildcard not in sans:
                    sans.append(wildcard)
            elif not sans:
                sans = [f"www.{main}"]
            domain_lines.append(f"          - main: '{main}'")
            if sans:
                sans_yaml = ", ".join(f"'{s}'" for s in sans)
                domain_lines.append(f"            sans: [{sans_yaml}]")
        domains_block = "\n".join(domain_lines)
        block = (
            f"    # ---------- {router_id}: catch-all -> host-side Apache "
            f"(resolver {name}) ----------\n"
            f"    {router_id}:\n"
            f"      rule: '{rule}'\n"
            f"      priority: 2\n"
            f"      entryPoints:\n"
            f"        - websecure\n"
            f"      service: apache\n"
            f"      tls:\n"
            f"        certResolver: {name}\n"
            f"        domains:\n"
            f"{domains_block}"
        )
        blocks.append(block)
    return "\n\n".join(blocks), resolvers


def build_acme_challenge_block(resolvers: dict[str, tuple[str, str | None]]) -> str:
    """Build the ACME challenge command-line flags for one or more resolvers.

    Returns the multi-line YAML fragment that goes under the traefik
    service's ``command:`` list, indented to match (6 spaces). One block
    of flags per resolver name:

      --certificatesresolvers.<name>.acme.email=...
      --certificatesresolvers.<name>.acme.storage=/letsencrypt/<name>.json
      --certificatesresolvers.<name>.acme.{httpchallenge|dnschallenge}=...

    Each resolver gets its own ``acme-<name>.json`` storage so HTTP-01
    and per-provider DNS-01 caches don't collide. ``ACME_EMAIL`` is
    shared across all resolvers (single contact email per deploy).

    Two challenge types:

    * ``http-01`` - HTTP-01 challenge on port 80. Per-host certs.
      Requires :80 reachable; no DNS credentials needed.

    * ``dns-01-wildcard`` - DNS-01 challenge via lego's DNS plugin.
      Wildcard certs, works behind firewalled :80. Requires the
      provider's API credentials in env vars (drop them in ``.env``;
      they pass through via ``env_file``).
    """
    if not resolvers:
        raise SystemExit("No cert resolvers requested - at least one domain must want a cert.")
    parts: list[str] = []
    for name, (tls_mode, dns_provider) in resolvers.items():
        # Per-resolver email + storage. ACME_EMAIL is one variable shared
        # by all resolvers; storage is per-resolver to avoid collision.
        parts.append(f'      - "--certificatesresolvers.{name}.acme.email=${{ACME_EMAIL:?set ACME_EMAIL in .env}}"')
        parts.append(f'      - "--certificatesresolvers.{name}.acme.storage=/letsencrypt/acme-{name}.json"')
        if tls_mode == "http-01":
            parts.append(f'      - "--certificatesresolvers.{name}.acme.httpchallenge=true"')
            parts.append(f'      - "--certificatesresolvers.{name}.acme.httpchallenge.entrypoint=web"')
        elif tls_mode == "dns-01-wildcard":
            if not dns_provider:
                raise SystemExit(f"resolver {name!r} is dns-01-wildcard but missing dns_provider.")
            parts.append(f'      - "--certificatesresolvers.{name}.acme.dnschallenge=true"')
            parts.append(f'      - "--certificatesresolvers.{name}.acme.dnschallenge.provider={dns_provider}"')
            # 120s gives most public DNS resolvers time to converge before
            # lego asks LE to validate. Lower for fast providers, raise
            # if you hit "TXT record not found" on validation. The flag
            # name is `propagation.delaybeforechecks` (plural) since lego
            # renamed it from the deprecated `delaybeforecheck`; takes a
            # Go duration string.
            parts.append(
                f'      - "--certificatesresolvers.{name}.acme.dnschallenge.propagation.delaybeforechecks=120s"'
            )
        else:
            raise SystemExit(f"Unsupported tls_mode {tls_mode!r} for resolver {name!r}.")
    return "\n".join(parts)


def render_compose(template: str, resolvers: dict[str, tuple[str, str | None]]) -> str:
    """Render docker-compose.yml with one or more ACME resolver blocks.

    Replaces the ``# __ACME_CHALLENGE__`` marker (at 6-space indent under
    ``command:``) with the combined resolver flags. The rest of the
    file is passed through unchanged.
    """
    block = build_acme_challenge_block(resolvers)
    return template.replace("      # __ACME_CHALLENGE__", block)


def prompt(label: str, default: str | None = None, blank: str | None = None) -> str:
    """Read a non-empty value from stdin. Accept Enter as the default if one is supplied.

    Enter alone returns the default (when one is given), which makes it
    impossible to express "deliberately blank" by pressing Enter while a
    default is shown. To override a default with empty string, the caller
    can pass a ``blank=`` sentinel string the user can type to mean
    "really, blank" - typically ``"-"`` for prompts where empty input
    has its own semantics (e.g. apache catch-all "match any host"). The
    sentinel is per-call so the label can mention it: passing
    ``blank="-"`` lets the prompt say ``'-' = match any host``.
    """
    suffix = f" [{default}]" if default else ""
    while True:
        raw = input(f"  {label}{suffix}: ").strip()
        if blank is not None and raw == blank:
            return ""
        if raw:
            return raw
        if default is not None:
            return default
        print("    (required)")


def optional_prompt(label: str) -> str | None:
    """Like ``prompt`` but explicitly allows blank input.

    Returns None on blank input. Used for "configure or skip" questions
    where pressing Enter must mean "no, skip this feature" rather than
    "accept default".
    """
    raw = input(f"  {label}: ").strip()
    return raw or None


def confirm(label: str) -> bool:
    """Read a y/N answer from stdin; default is No."""
    return input(f"\n{label} [y/N] ").strip().lower() == "y"


def _parse_env_keys(text: str) -> set[str]:
    """Return the set of variable names defined in a .env file body.

    Treats anything matching ``KEY=...`` at start-of-line (after optional
    whitespace) as a definition; ignores blank lines and ``#`` comments.
    Doesn't try to be a full POSIX env-file parser - just enough to
    decide whether ``render_env`` should add its own line for a given
    key or defer to the local file.
    """
    keys: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" in stripped:
            keys.add(stripped.split("=", 1)[0].strip())
    return keys


def mask_env_lines(env_text: str) -> list[str]:
    """The lines of a .env body with every value replaced by its length, so the
    deploy log shows which variables are set without showing secrets."""
    out = []
    for line in env_text.splitlines():
        key, sep, value = line.partition("=")
        if not sep or line.lstrip().startswith("#"):
            out.append(line)
        else:
            out.append(f"{key}=<{len(value)} chars>" if value else f"{key}=")
    return out


def render_env(acme_email: str, local_env_path: Path | None = None) -> str:
    """Build the .env body that gets pushed to the remote.

    Always emits ``ACME_EMAIL`` (from the interview / config) and an
    empty ``TRAEFIK_DASHBOARD_AUTH=`` placeholder, unless either is
    already defined in ``local_env_path`` - in which case the local
    file's value is preserved verbatim (comments included) and the
    rendered line is omitted.

    If ``local_env_path`` exists and is non-empty, its full contents
    follow the rendered header, separated by a marker comment. Useful
    for keeping DNS provider secrets (``CLOUDFLARE_DNS_API_TOKEN``,
    ``NAMECHEAP_API_KEY``, ``ZONEEDIT_AUTH_TOKEN``, etc.) under local
    version control of the host running deploy.py - drop them in
    ``edge/.env`` (which is gitignored) and they get pushed
    alongside the rest of the deploy on every run.
    """
    local_text = ""
    local_keys: set[str] = set()
    if local_env_path is not None and local_env_path.exists():
        local_text = local_env_path.read_text(encoding="utf-8")
        local_keys = _parse_env_keys(local_text)

    parts = ["# Rendered by edge/deploy.py. Edit on the server to change values."]
    if "ACME_EMAIL" not in local_keys:
        parts.append(f"ACME_EMAIL={acme_email}")
    if "TRAEFIK_DASHBOARD_AUTH" not in local_keys:
        parts.append("TRAEFIK_DASHBOARD_AUTH=")

    rendered = "\n".join(parts) + "\n"
    if local_text:
        # Trailing newline before the marker so the local file's first
        # line doesn't run into the rendered header.
        sep = "\n# --- Appended from local edge/.env (kept gitignored) ---\n"
        if not local_text.endswith("\n"):
            local_text += "\n"
        return rendered + sep + local_text
    return rendered


def render_routes(
    template: str,
    dev1_host: str,
    dev1_url: str,
    dev1_resolver: str,
    prod1_host: str,
    prod1_url: str,
    prod1_resolver: str,
    apache_url: str,
    apache_default_domain: str | None,
    apache_domains_struct: list[dict],
    default_tls_mode: str,
    default_dns_provider: str | None,
) -> tuple[str, dict[str, tuple[str, str | None]]]:
    r"""Patch placeholder hostnames, target URLs, and apache router(s) in routes.yml.

    Replaces:

    * ``dev1.example.com`` / ``prod1.example.com`` with real hostnames.
    * The placeholder LAN URLs with the resolved target URLs.
    * ``__DEV1_RESOLVER__`` / ``__PROD1_RESOLVER__`` with each named
      target's chosen cert resolver.
    * ``    # __APACHE_ROUTERS__`` with one or more apache router blocks
      (one per resolver group; see ``build_apache_routers_yaml``).
    * ``    # __APACHE_FALLBACK_ROUTER__`` / ``  # __APACHE_FALLBACK_MIDDLEWARE__``
      with the no-DNS fallback router/middleware (or empty when
      ``apache_default_domain`` is None).
    * The placeholder apache backend URL with the real one.

    Returns ``(rendered_yaml, resolvers_used)``. ``resolvers_used`` is
    every resolver name referenced anywhere in the file - dev1, prod1,
    each apache group, and (if enabled) the apache-default fallback.
    The caller passes this dict to ``render_compose`` so docker-compose.yml
    declares the matching certificate resolvers.
    """
    apache_routers_block, apache_resolvers = build_apache_routers_yaml(
        apache_domains_struct, default_tls_mode, default_dns_provider
    )

    # Pick the fallback's resolver: prefer the resolver that already
    # serves apache_default_domain (so the cert is shared), else the
    # global default. Without this, fallback would need a separate cert
    # provisioned just for the default-domain pin.
    fallback_resolver = resolver_name(default_tls_mode, default_dns_provider)
    if apache_default_domain:
        for entry in apache_domains_struct:
            if entry["main"] == apache_default_domain:
                tm, dp = effective_tls_for_entry(entry, default_tls_mode, default_dns_provider)
                fallback_resolver = resolver_name(tm, dp)
                break

    fb_router, fb_mw = build_apache_fallback(apache_default_domain, fallback_resolver)

    # Build the union of resolvers referenced anywhere - apache groups
    # plus dev1 / prod1 plus (if enabled) the fallback. The default
    # tls_mode + dns_provider supplies the (tls_mode, dns_provider) tuple
    # for the dev1 / prod1 resolver names; the apache groups carry their
    # own. Fallback shares whatever resolver it pinned to.
    all_resolvers: dict[str, tuple[str, str | None]] = dict(apache_resolvers)
    default_pair = (
        default_tls_mode,
        default_dns_provider if default_tls_mode == "dns-01-wildcard" else None,
    )
    for name in (dev1_resolver, prod1_resolver):
        if name not in all_resolvers:
            all_resolvers[name] = default_pair

    apache_routers_replacement = apache_routers_block or "    # (no apache routers - apache.domains was empty)"
    rendered = (
        template.replace("dev1.example.com", dev1_host)
        .replace("prod1.example.com", prod1_host)
        .replace("http://192.168.1.50:8080", dev1_url)
        .replace("http://192.168.1.51:8080", prod1_url)
        .replace("__DEV1_RESOLVER__", dev1_resolver)
        .replace("__PROD1_RESOLVER__", prod1_resolver)
        .replace("http://127.0.0.1:8080", apache_url)
        .replace("    # __APACHE_ROUTERS__", apache_routers_replacement)
        .replace("    # __APACHE_FALLBACK_ROUTER__", fb_router)
        .replace("  # __APACHE_FALLBACK_MIDDLEWARE__", fb_mw)
    )
    return rendered, all_resolvers


def ssh_args(identity: str | None, port: int | None) -> list[str]:
    """Build the optional [-i KEY] [-p PORT] argv tail for ssh.

    Identity is path-converted via to_msys_path so MSYS-side ssh on
    Windows doesn't choke on a Windows-style ``C:\\users\\...`` argument.
    No-op on non-Windows.
    """
    out: list[str] = []
    if identity:
        out += ["-i", to_msys_path(identity)]
    if port:
        out += ["-p", str(port)]
    return out


def run(cmd: list[str]) -> None:
    """Print and execute a command, raising CalledProcessError on non-zero exit."""
    print(f"  $ {' '.join(cmd)}")
    subprocess.run(cmd, check=True)


def repair_console_output() -> None:
    """Turn the Windows console's newline handling back on if a child left it off.

    An MSYS2 / Cygwin ssh shares this script's console and can exit with
    ``ENABLE_PROCESSED_OUTPUT`` cleared. The console then draws each
    CR LF as the glyphs ``♪◙`` and never starts a new line. Call this
    after every ssh child that inherits the console. Does nothing on
    other platforms or when stdout is redirected.
    """
    if sys.platform != "win32":
        return
    enable_processed_output = 0x0001
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel32.GetStdHandle(-11))  # STD_OUTPUT_HANDLE
    mode = ctypes.c_ulong()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return
    if not mode.value & enable_processed_output:
        kernel32.SetConsoleMode(handle, mode.value | enable_processed_output)


def _ssh_run_clean(
    cmd: list[str],
    stdin_input: str | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    r"""subprocess.run wrapper safe for piping bash heredocs over ssh.

    Critical Windows-specific bug this avoids: Python's text-mode
    subprocess (``text=True``) translates every ``\n`` in the input
    string to ``os.linesep`` (i.e. ``\r\n``) on the way to the child
    process's stdin. The right call when the child is a Windows
    program reading text - but here the child is ssh, which forwards
    the bytes verbatim to a *remote bash* expecting LF endings. Each
    line of the bash script then arrives with a trailing ``\r``, which
    sometimes survives as part of variable values, breaks ``case``
    parsing, and causes bash exits that ssh propagates as 255.

    This helper bypasses TextIOWrapper by writing stdin as raw UTF-8
    bytes (no translation), then decodes captured stdout / stderr from
    UTF-8 with replacement on errors. Outwardly looks the same as
    ``subprocess.run(... text=True, capture_output=True)``, but with
    intact line endings on the wire.
    """
    stdin_bytes = stdin_input.encode("utf-8") if stdin_input is not None else None
    proc = subprocess.run(
        cmd,
        input=stdin_bytes,
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    return subprocess.CompletedProcess(
        args=proc.args,
        returncode=proc.returncode,
        stdout=(proc.stdout or b"").decode("utf-8", errors="replace"),
        stderr=(proc.stderr or b"").decode("utf-8", errors="replace"),
    )


def run_streaming_ssh(cmd: list[str], script: str) -> int:
    """Open one ssh session, stream a bash script through stdin, print output live.

    Threading model: a daemon thread feeds the script into the child's stdin
    while the main thread reads stdout/stderr (merged) line by line and
    prints. This lets the deploy run as a single ssh authentication: the
    child is ``ssh user@host bash -s``, all the deploy work flows through
    that one connection, fail2ban / sshguard see only one auth attempt for
    the whole deploy.

    Bytes-mode I/O on both ends so Windows-side TextIOWrapper can't
    translate ``\\n`` to ``\\r\\n`` on the way to bash, and so any non-UTF-8
    byte in remote output gets replacement-decoded instead of crashing.

    Returns the bash session's exit code. KeyboardInterrupt during
    streaming terminates the child cleanly and re-raises.
    """
    with subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    ) as proc:

        def feed() -> None:
            try:
                assert proc.stdin is not None
                proc.stdin.write(script.encode("utf-8"))
                proc.stdin.close()
            except OSError:  # BrokenPipeError
                pass

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()

        assert proc.stdout is not None
        try:
            while True:
                line_bytes = proc.stdout.readline()
                if not line_bytes:
                    break
                repair_console_output()
                sys.stdout.write(line_bytes.decode("utf-8", errors="replace"))
                sys.stdout.flush()
        except KeyboardInterrupt:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise

        feeder.join(timeout=2)
        return proc.wait()


def run_ssh_with_backoff(
    cmd: list[str],
    stdin_input: str | None = None,
    backoffs: list[int] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run an ssh command and retry on ssh-level transport failures.

    Returncode 255 = ssh's own error (connect timeout, network reset,
    etc.) - distinct from a remote command's non-zero exit. By the time
    a caller invokes this in the deploy flow, auth has already succeeded
    in the upfront ``verify_ssh_password`` probe, so 255 here means a
    transient TCP-level blip (ISP NAT, the host's connection tracking
    glitching after a docker restart, MaxStartups, sshguard cooldown,
    etc.) - safe to backoff-retry without adding to any auth-failure
    tally that fail2ban / sshguard would notice.

    Default schedule: 5 s -> 15 s -> 45 s between four total attempts
    (~65 s of waiting before giving up). Override via ``backoffs`` for
    a different cadence; pass ``[]`` to disable retries entirely.

    Routes stdin through ``_ssh_run_clean`` so bash heredocs survive
    Windows-side newline translation intact.
    """
    if backoffs is None:
        backoffs = [5, 15, 45]
    total_attempts = len(backoffs) + 1
    proc = _ssh_run_clean(cmd, stdin_input)
    for i, delay in enumerate(backoffs, start=1):
        if proc.returncode != 255:
            break
        snippet = (proc.stderr or "").strip().splitlines()[0] if proc.stderr else "<no stderr>"
        print(
            f"  ssh transient failure (attempt {i}/{total_attempts}): {snippet[:160]}",
            file=sys.stderr,
        )
        print(f"  Retrying in {delay}s...", file=sys.stderr)
        time.sleep(delay)
        proc = _ssh_run_clean(cmd, stdin_input)
    return proc


def ssh_supports_multiplex(ssh_bin: str) -> bool:
    """Return True iff the local ssh binary reliably supports ControlMaster.

    Windows native OpenSSH (banner ``OpenSSH_for_Windows_*``) handles the
    control socket inconsistently and fails subsequent commands with
    ``getsockname failed: Not a socket``. Cygwin / MSYS2 / Git-Bash and
    Linux / macOS work - though direct-exec slave attach on Windows MSYS2
    is still flaky (handled separately with WIN_DIRECT_SLAVE_UNRELIABLE).
    """
    try:
        result = subprocess.run([ssh_bin, "-V"], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return False
    banner = (result.stderr + result.stdout).lower()
    return "for_windows" not in banner


def can_connect_without_password(ssh_bin: str, ssh_target: str, identity: str | None, port: int | None) -> bool:
    """Probe whether SSH key / agent auth works (no password required).

    Uses ``BatchMode=yes`` so ssh refuses to prompt - if it returns 0 the
    server accepts our keys, if it returns non-zero we'll need a password.
    Capped at 10 seconds so an unreachable host fails the probe quickly.
    """
    cmd = [
        ssh_bin,
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ControlMaster=no",
        "-o",
        "ControlPath=none",
        *DEFAULT_SSH_OPTS,
    ]
    if identity:
        cmd += ["-i", to_msys_path(identity)]
    if port:
        cmd += ["-p", str(port)]
    cmd += [ssh_target, "true"]
    try:
        # BatchMode never reads input; DEVNULL keeps ssh off the console.
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=15)
    except (subprocess.TimeoutExpired, OSError):
        return False
    finally:
        repair_console_output()
    return result.returncode == 0


def write_password_file(password: str) -> str:
    """Write ``password`` to a fresh 0600 temp file for ``sshpass -f``.

    Returns the path. Caller is responsible for unlinking it.
    """
    fd, path = tempfile.mkstemp(prefix="lan-edge-pwd-")
    try:
        os.write(fd, password.encode())
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        # Windows ignores POSIX mode bits; permissions are inherited from the
        # temp dir, which is per-user anyway.
        pass
    return path


def verify_ssh_password(
    sshpass_bin: str,
    ssh_bin: str,
    ssh_target: str,
    sshopts: list[str],
) -> tuple[str, str] | None:
    """Prompt for SSH password and verify with one test connection.

    Single attempt only: rapid in-script password retries are exactly the
    pattern fail2ban / sshguard / similar brute-force blacklists are tuned
    to detect, and a wrong password tripping the lockout is much worse
    than just bailing now and letting the user re-run after they've
    confirmed the password manually (e.g. via ``ssh <target>`` once).

    On sshpass exit 5 the helper unlinks the password file, prints a
    pointed diagnostic, and returns None. Any other non-zero exit aborts
    the same way (network / host-key / transport problems aren't fixed
    by re-prompting).

    Returns ``(password, password_file_path)`` on success - caller owns
    unlinking ``password_file_path``. Returns None on user abort,
    rejection, transport failure, or timeout.
    """
    try:
        password = getpass.getpass(f"  SSH password for {ssh_target}: ")
    except (EOFError, KeyboardInterrupt):
        print("\nAborted.")
        return None
    if not password:
        print("  No password entered.", file=sys.stderr)
        return None

    pwd_file = write_password_file(password)
    # sshpass is the cmd[0] exec - keep its path in native form for
    # subprocess CreateProcess. The -f arg gets MSYS-converted because
    # MSYS sshpass parses it as a file path. ssh_bin similarly stays
    # native; sshpass execs it via the MSYS layer which accepts either.
    test_cmd = [sshpass_bin, "-f", to_msys_path(pwd_file), ssh_bin, *sshopts, ssh_target, "true"]
    try:
        proc = subprocess.run(
            test_cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        try:
            os.unlink(pwd_file)
        except OSError:
            pass
        print("  ssh test connection timed out.", file=sys.stderr)
        return None
    finally:
        repair_console_output()

    if proc.returncode == 0:
        print("  Password accepted.\n")
        return password, pwd_file

    try:
        os.unlink(pwd_file)
    except OSError:
        pass

    if proc.returncode == 5:
        print(
            "  Password rejected by ssh.\n"
            "  Verify it manually before re-running this script:\n"
            f"    ssh {ssh_target} true\n"
            "  Avoid rapid retries - they can trip fail2ban / sshguard /\n"
            "  similar brute-force blacklists on the remote host. If you've\n"
            "  recently failed several attempts, wait the lockout window\n"
            "  (typically 10 minutes) before trying again.",
            file=sys.stderr,
        )
        return None

    print(f"  ssh test failed (exit {proc.returncode}):", file=sys.stderr)
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr)
    return None


def make_master_socket_path(ssh_target: str, port: int | None) -> str:
    """Return a socket path under ``~/.ssh/`` for the multiplex master.

    Using ``~/.ssh/`` instead of a system temp dir avoids two classes of
    bug: socket-path-too-long (Linux's ``sun_path`` is 108 bytes and
    ``$TMPDIR`` can be deep) and Windows AF_UNIX flakiness in NTFS temp
    locations. Creates the directory if needed.
    """
    ssh_dir = Path.home() / ".ssh"
    ssh_dir.mkdir(mode=0o700, exist_ok=True)
    safe_target = ssh_target.replace("@", "+at+").replace("/", "_")
    port_part = f"+{port}" if port else ""
    suffix = secrets.token_hex(4)
    return str(ssh_dir / f"lan-edge.{safe_target}{port_part}.{suffix}")


def open_ssh_master(ssh_bin: str, ssh_target: str, identity: str | None, port: int | None, socket_path: str) -> bool:
    """Open an SSH multiplex master connection to ``ssh_target``.

    Uses ``-M -f -N`` so the master backgrounds itself after authentication
    - this is the single password / 2FA prompt for the whole deploy.
    Verifies the result with ``ssh -O check``. Returns True on success,
    False if the master could not be established (in which case the caller
    falls back to per-command authentication).
    """
    sock_arg = to_msys_path(socket_path)
    cmd = [
        ssh_bin,
        "-M",
        "-f",
        "-N",
        *DEFAULT_SSH_OPTS,
        "-o",
        f"ControlPath={sock_arg}",
        "-o",
        "ControlPersist=yes",
    ]
    if identity:
        cmd += ["-i", to_msys_path(identity)]
    if port:
        cmd += ["-p", str(port)]
    cmd.append(ssh_target)

    print(f"  Opening SSH master connection to {ssh_target} (auth prompt here, if any)...")
    try:
        result = subprocess.run(cmd, check=False)
    except FileNotFoundError:
        print(f"  {ssh_bin} not found.", file=sys.stderr)
        return False
    finally:
        repair_console_output()
    if result.returncode != 0:
        return False

    check = subprocess.run(
        [ssh_bin, "-O", "check", "-o", f"ControlPath={sock_arg}", ssh_target],
        capture_output=True,
        text=True,
        check=False,
    )
    return check.returncode == 0


def close_ssh_master(ssh_bin: str, ssh_target: str, socket_path: str) -> None:
    """Tell the SSH multiplex master to exit. Silent on errors (best effort)."""
    subprocess.run(
        [ssh_bin, "-O", "exit", "-o", f"ControlPath={to_msys_path(socket_path)}", ssh_target],
        check=False,
        capture_output=True,
        text=True,
    )


def remote_pre_flight(
    ssh_prefix: list[str],
    ssh_bin: str,
    ssh_target: str,
    sshopts: list[str],
    remote_dir: str,
    *,
    do_backup: bool,
    use_sudo: bool = True,
    sudo_password: str | None = None,
) -> bool:
    """Bundle docker check + KVM check + (optional) config backup in one ssh call.

    A single round trip costs one password prompt on platforms where slave
    multiplex doesn't help (Windows MSYS2). Returns True on success, False
    if docker / compose are missing (with help printed).

    Backup is conditional: skipped when ``--reuse`` is in effect (caller
    passes ``do_backup=False``).
    """
    backup_block = ""
    if do_backup:
        backup_block = f"""\
echo '== backup'
if cd {remote_dir} 2>/dev/null; then
    TS=$(date +%Y%m%d-%H%M%S)
    for f in .env dynamic/routes.yml; do
        if [ -f "$f" ]; then
            (umask 077 && cp "$f" "$f.bak-$TS")
            echo "  backed up $f -> $f.bak-$TS"
        fi
    done
fi
"""

    want_sudo = "1" if use_sudo else "0"
    # Embed the password so the remote `sudo -S` can read it from stdin
    # without re-prompting the user. The script body is encrypted by ssh
    # in transit; on the remote it lives only in the bash subshell's
    # memory for the duration of the script. shlex.quote handles every
    # character (spaces, quotes, $, backslashes) safely.
    password_decl = ""
    if use_sudo and sudo_password:
        password_decl = f"PASSWORD={shlex.quote(sudo_password)}\n"

    script = f"""\
set +e
{password_decl}WANT_SUDO={want_sudo}
REMOTE_DIR={shlex.quote(remote_dir)}

# sudo helper: feed the SSH password to `sudo -S` if PASSWORD is set
# (matches how upload.sh feeds passwords via sshpass), else fall back to
# `sudo -n` which only succeeds with passwordless sudo.
sudo_priv() {{
    if [ -n "${{PASSWORD:-}}" ]; then
        echo "$PASSWORD" | sudo -S -p '' -- "$@"
    else
        sudo -n -- "$@"
    fi
}}

# Try to enter the deploy dir. If it doesn't exist (first deploy) we
# can't ask docker compose anything project-scoped - leave HAS_DIR=0
# and skip self-detection / state reporting accordingly.
HAS_DIR=0
SELF_TRAEFIK_ID=""
SELF_TRAEFIK_STATE=""
if eval cd "$REMOTE_DIR" 2>/dev/null; then
    HAS_DIR=1
    SELF_TRAEFIK_ID=$(docker compose ps -q traefik 2>/dev/null)
    if [ -n "$SELF_TRAEFIK_ID" ]; then
        SELF_TRAEFIK_STATE=$(docker inspect --format='{{{{.State.Status}}}}' "$SELF_TRAEFIK_ID" 2>/dev/null)
    fi
fi
echo "HAS_DIR=$HAS_DIR"
echo "SELF_TRAEFIK_STATE=$SELF_TRAEFIK_STATE"

echo '== docker'
command -v docker >/dev/null 2>&1 || exit 10
docker compose version >/dev/null 2>&1 || exit 11
docker info >/dev/null 2>&1 || exit 12
echo '== ports'
# Check that :80 and :443 are free for Traefik. Without sudo, the kernel
# hides the listening process's name for sockets owned by other users
# (apache -> www-data, nginx -> nginx, etc.). With WANT_SUDO=1 we try
# sudo (passwordless or with the SSH password); on success ss -tlnp
# returns definitive names, otherwise fall back to systemctl-probing
# the common culprits.
if command -v ss >/dev/null 2>&1; then
    SUDO_TRIED=0
    SUDO_OK=0
    if [ "$WANT_SUDO" = "1" ]; then
        SUDO_TRIED=1
        if sudo_priv true >/dev/null 2>&1; then
            SUDO_OK=1
        fi
    fi
    echo "SUDO_TRIED=$SUDO_TRIED"
    echo "SUDO_OK=$SUDO_OK"

    port_busy=0
    for p in 80 443; do
        if ss -tln "sport = :$p" 2>/dev/null | tail -n +2 | grep -q LISTEN; then
            if [ "$SUDO_OK" = "1" ]; then
                proc=$(sudo_priv ss -tlnp "sport = :$p" 2>/dev/null | tail -n +2 \\
                       | sed -n 's/.*users:(("\\([^"]*\\)".*/\\1/p' | head -1)
            else
                proc=$(ss -tlnp "sport = :$p" 2>/dev/null | tail -n +2 \\
                       | sed -n 's/.*users:(("\\([^"]*\\)".*/\\1/p' | head -1)
            fi
            if [ -z "$proc" ]; then
                for svc in apache2 httpd nginx lighttpd caddy traefik; do
                    if systemctl is-active --quiet "$svc" 2>/dev/null; then
                        proc="$svc (probable)"
                        break
                    fi
                done
            fi
            [ -z "$proc" ] && proc="unknown"

            # Self-detection: if the listener is docker-proxy / traefik
            # and *our* compose project has a traefik container, the
            # port is held by us (not a conflict). Report informationally
            # and skip the abort.
            is_self=0
            case "$proc" in
                docker-proxy*|traefik*)
                    [ -n "$SELF_TRAEFIK_ID" ] && is_self=1
                    ;;
            esac
            if [ "$is_self" = "1" ]; then
                echo "PORT_${{p}}_SELF=$proc"
            else
                echo "PORT_${{p}}=$proc"
                port_busy=1
            fi
        fi
    done
    [ $port_busy -eq 1 ] && exit 13
else
    echo "PORT_CHECK_SKIPPED=ss command missing"
fi
echo '== kvm'
if [ -e /dev/kvm ]; then
    echo "KVM_OK"
else
    echo "KVM_MISSING"
fi
{backup_block}
echo '== done'
"""
    proc = run_ssh_with_backoff(
        [*ssh_prefix, ssh_bin, *sshopts, ssh_target, "bash", "-s"],
        stdin_input=script,
    )

    if proc.returncode == 255:
        print("  Could not reach the remote after retries.", file=sys.stderr)
        if proc.stderr:
            print(f"  Last ssh error: {proc.stderr.strip().splitlines()[-1][:200]}", file=sys.stderr)
        print(
            "\n  The deploy hasn't started yet - no files pushed, no\n"
            "  containers touched. Common causes:\n"
            "    - transient network blip (try again in a moment)\n"
            "    - fail2ban / sshguard banning your IP from the burst of\n"
            "      connections (probe + verify + pre-flight in quick\n"
            "      succession can trip aggressive rules)\n"
            "    - host-side firewall just engaged (ufw / iptables)\n"
            "    - SSH server's MaxStartups limit exceeded\n"
            "  Verify SSH manually before retrying:\n"
            f"    ssh {ssh_target} true\n",
            file=sys.stderr,
        )
        return False

    if proc.returncode == 10:
        print("  docker missing on remote.", file=sys.stderr)
        print(DOCKER_INSTALL_HELP, file=sys.stderr)
        return False
    if proc.returncode == 11:
        print("  docker compose plugin missing on remote.", file=sys.stderr)
        print(DOCKER_INSTALL_HELP, file=sys.stderr)
        return False
    if proc.returncode == 12:
        print("  docker daemon socket not accessible by this user.", file=sys.stderr)
        print(DOCKER_ACCESS_HELP, file=sys.stderr)
        return False
    if proc.returncode == 13:
        print("  Required ports :80 / :443 are already in use on the remote.\n", file=sys.stderr)
        port_holders: dict[int, str] = {}
        for line in proc.stdout.splitlines():
            if line.startswith("PORT_80="):
                port_holders[80] = line[len("PORT_80=") :]
            elif line.startswith("PORT_443="):
                port_holders[443] = line[len("PORT_443=") :]
        for p in (80, 443):
            if p in port_holders:
                print(f"    :{p:<3} -> {port_holders[p]}", file=sys.stderr)
        print(file=sys.stderr)
        print(PORT_CONFLICT_HELP, file=sys.stderr)
        holders_blob = " ".join(port_holders.values()).lower()
        if "apache" in holders_blob or "httpd" in holders_blob:
            print(APACHE_REMEDIATION, file=sys.stderr)
        elif "nginx" in holders_blob:
            print(NGINX_REMEDIATION, file=sys.stderr)
        return False
    if proc.returncode != 0:
        print(f"  remote pre-flight failed (exit {proc.returncode}):", file=sys.stderr)
        if proc.stderr:
            print(proc.stderr.rstrip(), file=sys.stderr)
        return False

    out = proc.stdout
    print("  docker + compose OK.")

    # Existing-deployment awareness: report what was running before the
    # push, and warn if the container is in a state that 'docker compose
    # up -d' alone won't fix (restarting / exited).
    self_state = ""
    for line in out.splitlines():
        if line.startswith("SELF_TRAEFIK_STATE="):
            self_state = line[len("SELF_TRAEFIK_STATE=") :].strip()
            break
    if self_state:
        print(f"  Existing traefik container: {self_state}")
        if self_state in ("restarting", "exited", "dead"):
            print(
                f"    Note: container is '{self_state}'. 'docker compose up -d' alone\n"
                "          may treat it as up-to-date and not restart it. Re-run\n"
                "          with --recreate to force a clean restart.",
                file=sys.stderr,
            )

    # Self-bound ports (docker-proxy / traefik from our compose project)
    # are reported informationally - they're not a conflict, just a note
    # that the existing deployment is still serving.
    self_ports = []
    for line in out.splitlines():
        if line.startswith("PORT_80_SELF="):
            self_ports.append(("80", line[len("PORT_80_SELF=") :].strip()))
        elif line.startswith("PORT_443_SELF="):
            self_ports.append(("443", line[len("PORT_443_SELF=") :].strip()))

    if "PORT_CHECK_SKIPPED=" in out:
        print("  Ports :80 / :443: not checked (ss command missing).")
    elif self_ports:
        sudo_note = ""
        if "SUDO_TRIED=1" in out:
            sudo_note = " (sudo authoritative)" if "SUDO_OK=1" in out else ""
        held_by = ", ".join(f":{p} -> {proc_name}" for p, proc_name in self_ports)
        print(f"  Ports :80 / :443: held by THIS deployment ({held_by}).{sudo_note}")
    else:
        sudo_note = ""
        if "SUDO_TRIED=1" in out:
            sudo_note = (
                " (sudo authoritative)"
                if "SUDO_OK=1" in out
                else " (sudo unavailable; would need NOPASSWD for full detection)"
            )
        print(f"  Ports :80 / :443: free.{sudo_note}")

    if "KVM_OK" in out:
        print("  KVM: /dev/kvm present.")
    else:
        print(KVM_INFO)
    if do_backup:
        for line in out.splitlines():
            if line.startswith("  backed up "):
                print(line)
    return True


POST_LAUNCH_SCRIPT = r"""
set +e
__PASSWORD_DECL__WANT_SUDO=__WANT_SUDO__

sudo_priv() {
    if [ -n "${PASSWORD:-}" ]; then
        echo "$PASSWORD" | sudo -S -p '' -- "$@"
    else
        sudo -n -- "$@"
    fi
}

cd __REMOTE_DIR__ 2>/dev/null || { echo "FAIL: cannot cd to __REMOTE_DIR__"; exit 30; }

echo
echo "=== docker compose status ==="
docker compose ps

echo
echo "=== container details ==="
TRAEFIK_ID=$(docker compose ps -q traefik 2>/dev/null)
if [ -z "$TRAEFIK_ID" ]; then
    echo "  traefik service NOT running."
    echo
    echo "  --- docker compose ps -a (including stopped) ---"
    docker compose ps -a
    echo
    echo "  --- last 100 log lines from any traefik attempt ---"
    docker compose logs --tail=100 traefik 2>&1 | tail -100
    exit 31
fi
NAME=$(docker inspect --format='{{.Name}}' "$TRAEFIK_ID" 2>/dev/null | sed 's|^/||')
STATUS=$(docker inspect --format='{{.State.Status}}' "$TRAEFIK_ID" 2>/dev/null)
RESTARTS=$(docker inspect --format='{{.RestartCount}}' "$TRAEFIK_ID" 2>/dev/null)
STARTED=$(docker inspect --format='{{.State.StartedAt}}' "$TRAEFIK_ID" 2>/dev/null)
echo "  Name:     $NAME"
echo "  Status:   $STATUS  (restarts: $RESTARTS, started: $STARTED)"

echo
echo "=== container port mappings ==="
docker port "$TRAEFIK_ID" || echo "  (no ports exported)"

echo
echo "=== host listeners on :80 and :443 ==="
SUDO_OK=0
if [ "$WANT_SUDO" = "1" ] && sudo_priv true >/dev/null 2>&1; then
    SUDO_OK=1
fi
if [ "$SUDO_OK" = "1" ]; then
    sudo_priv ss -tlnp '( sport = :80 or sport = :443 )' 2>/dev/null
else
    echo "  (sudo unavailable; process names may be hidden)"
    ss -tlnp '( sport = :80 or sport = :443 )' 2>/dev/null
fi
[ -z "$(ss -tln 'sport = :80' 2>/dev/null | tail -n +2)"  ] && echo "  WARNING: nothing listening on :80"
[ -z "$(ss -tln 'sport = :443' 2>/dev/null | tail -n +2)" ] && echo "  WARNING: nothing listening on :443"

echo
echo "=== HTTP probes (from the edge host itself) ==="
for url in "http://localhost/" "https://localhost/"; do
    code=$(curl -sk -o /dev/null -w '%{http_code} (%{time_total}s)' --max-time 5 "$url" 2>&1)
    echo "  $url  ->  ${code:-FAIL}"
done

echo
echo "=== Traefik log entries (last 200 lines, filtered) ==="
docker logs --tail=200 "$TRAEFIK_ID" 2>&1 \
    | grep -iE 'error|warn|cert|entrypoint|listening|panic|fatal|denied|failed|bind' \
    | tail -25

if [ "$STATUS" != "running" ]; then
    exit 32
fi
"""


def post_launch_check(
    ssh_prefix: list[str],
    ssh_bin: str,
    ssh_target: str,
    sshopts: list[str],
    remote_dir: str,
    *,
    use_sudo: bool,
    sudo_password: str | None,
) -> int:
    """After ``docker compose up -d``, run a single bundled diagnostic ssh call.

    Reports container status, port mappings (host-side), listener bindings on
    :80 / :443, HTTP / HTTPS probe results from the edge host itself, and any
    recent error / warning / certificate / entrypoint log entries. All in one
    ssh round trip so password / 2FA prompts (if any) are minimised.

    Returns the remote exit code: 0 on healthy, 30+ on various trouble (31 =
    no traefik service, 32 = container not running). Caller prints the
    captured stdout regardless so the user always sees the diagnostic.
    """
    password_decl = ""
    if use_sudo and sudo_password:
        password_decl = f"PASSWORD={shlex.quote(sudo_password)}\n"
    want_sudo = "1" if use_sudo else "0"

    script = (
        POST_LAUNCH_SCRIPT.replace("__PASSWORD_DECL__", password_decl)
        .replace("__WANT_SUDO__", want_sudo)
        .replace("__REMOTE_DIR__", remote_dir)
    )

    proc = run_ssh_with_backoff(
        [*ssh_prefix, ssh_bin, *sshopts, ssh_target, "bash", "-s"],
        stdin_input=script,
    )

    if proc.stdout:
        print(proc.stdout, end="")
    if proc.stderr:
        print(proc.stderr, end="", file=sys.stderr)

    if proc.returncode == 255:
        print(
            "\n  Post-launch check skipped: SSH still unreachable after retry.\n"
            "  The deploy itself probably succeeded - rsync and 'docker compose\n"
            "  up -d' completed before this step. Common causes:\n"
            "    - transient network blip / ISP throttling / fail2ban backoff\n"
            "    - host-side firewall (ufw / iptables) tripped by the burst\n"
            "    - the host briefly rebooted or rotated public IP\n"
            "  Verify manually once the host is reachable:\n"
            f"    ssh {ssh_target} 'cd {remote_dir} && docker compose ps'\n"
            f"    ssh {ssh_target} 'cd {remote_dir} && docker compose logs traefik | tail -50'\n",
            file=sys.stderr,
        )

    return proc.returncode


def build_unified_deploy_script(
    *,
    remote_dir: str,
    sudo_password: str | None,
    use_sudo: bool,
    files: list[tuple[str, bytes]],
    do_backup: bool,
    do_recreate: bool,
    no_up: bool,
) -> str:
    """Build the full bash deploy script: one big text fed to one ssh session.

    Sections (each prints a banner so the live output is readable):

      1. Setup variables, sudo helper.
      2. Pre-flight: docker / docker-compose / docker-info / KVM / port check
         with self-detection of our own running traefik.
      3. Backup (when ``do_backup``) of every existing remote file that
         ``files`` overwrites, owner-only. A failed copy exits 20 before any
         upload.
      4. File uploads via base64 heredocs (no rsync / scp needed,
         everything goes through the existing ssh stdin pipe). A remote
         directory that can't be made or entered exits 21 before any upload.
         ``.env`` and its backups are made mode 600 first, also when an
         older deploy left them readable.
      5. ``docker compose up -d`` (unless ``no_up``).
      6. Post-launch: container status, port mappings, host listeners,
         HTTP probes, recent traefik log entries.

    All in one bash session = one ssh authentication for the whole
    deploy. ``files`` is a list of ``(remote_relpath, content_bytes)``
    pairs - content is base64-encoded and decoded on the remote.
    """
    lines: list[str] = []
    add = lines.append

    # ---- header / variables ----
    add("set -uo pipefail")
    if use_sudo and sudo_password:
        add(f"PASSWORD={shlex.quote(sudo_password)}")
    else:
        add("PASSWORD=")
    add(f"WANT_SUDO={'1' if use_sudo else '0'}")
    add(f"REMOTE_DIR={shlex.quote(remote_dir)}")
    add("")

    # ---- sudo helper ----
    add("sudo_priv() {")
    add('    if [ -n "${PASSWORD:-}" ]; then')
    add('        echo "$PASSWORD" | sudo -S -p "" -- "$@"')
    add("    else")
    add('        sudo -n -- "$@"')
    add("    fi")
    add("}")
    add("")

    # ---- existing-deployment self-detection ----
    add('echo "=== detect existing deployment ==="')
    add("HAS_DIR=0")
    add('SELF_TRAEFIK_ID=""')
    add('SELF_TRAEFIK_STATE=""')
    add('if eval cd "$REMOTE_DIR" 2>/dev/null; then')
    add("    HAS_DIR=1")
    add("    SELF_TRAEFIK_ID=$(docker compose ps -q traefik 2>/dev/null)")
    add('    if [ -n "$SELF_TRAEFIK_ID" ]; then')
    add("        SELF_TRAEFIK_STATE=$(docker inspect --format='{{.State.Status}}' \"$SELF_TRAEFIK_ID\" 2>/dev/null)")
    add("    fi")
    add("fi")
    add('echo "  HAS_DIR=$HAS_DIR  SELF_TRAEFIK_STATE=${SELF_TRAEFIK_STATE:-<none>}"')
    add("")

    # ---- pre-flight: docker, kvm, ports ----
    add('echo "=== pre-flight: docker / compose / kvm ==="')
    add('command -v docker >/dev/null 2>&1 || { echo "  FAIL: docker not installed"; exit 10; }')
    add('docker compose version >/dev/null 2>&1 || { echo "  FAIL: docker compose plugin missing"; exit 11; }')
    add(
        "docker info >/dev/null 2>&1 || "
        '{ echo "  FAIL: docker daemon socket not accessible (user not in docker group?)"; exit 12; }'
    )
    add('echo "  docker + compose OK"')
    add("if [ -e /dev/kvm ]; then")
    add('    echo "  KVM: /dev/kvm present"')
    add("else")
    add('    echo "  KVM: /dev/kvm missing (informational; not required for plain Docker)"')
    add("fi")
    add("")

    add('echo "=== pre-flight: ports :80 / :443 ==="')
    add("if command -v ss >/dev/null 2>&1; then")
    add("    SUDO_OK=0")
    add('    if [ "$WANT_SUDO" = "1" ] && sudo_priv true >/dev/null 2>&1; then')
    add("        SUDO_OK=1")
    add("    fi")
    add("    port_busy=0")
    add("    for p in 80 443; do")
    add('        if ss -tln "sport = :$p" 2>/dev/null | tail -n +2 | grep -q LISTEN; then')
    add('            if [ "$SUDO_OK" = "1" ]; then')
    add(
        '                proc=$(sudo_priv ss -tlnp "sport = :$p" 2>/dev/null | tail -n +2'
        ' | sed -n \'s/.*users:(("\\([^"]*\\)".*/\\1/p\' | head -1)'
    )
    add("            else")
    add(
        '                proc=$(ss -tlnp "sport = :$p" 2>/dev/null | tail -n +2'
        ' | sed -n \'s/.*users:(("\\([^"]*\\)".*/\\1/p\' | head -1)'
    )
    add("            fi")
    add('            if [ -z "$proc" ]; then')
    add("                for svc in apache2 httpd nginx lighttpd caddy traefik; do")
    add('                    if systemctl is-active --quiet "$svc" 2>/dev/null; then')
    add('                        proc="$svc (probable)"')
    add("                        break")
    add("                    fi")
    add("                done")
    add("            fi")
    add('            [ -z "$proc" ] && proc="unknown"')
    add("            is_self=0")
    add('            case "$proc" in')
    add("                docker-proxy*|traefik*)")
    add('                    [ -n "$SELF_TRAEFIK_ID" ] && is_self=1')
    add("                    ;;")
    add("            esac")
    add('            if [ "$is_self" = "1" ]; then')
    add('                echo "  :$p is held by THIS deployment ($proc) - OK"')
    add("            else")
    add('                echo "  FAIL: :$p is held by $proc"')
    add("                port_busy=1")
    add("            fi")
    add("        fi")
    add("    done")
    add("    [ $port_busy -eq 1 ] && exit 13")
    add('    echo "  ports :80 / :443 OK"')
    add("else")
    add('    echo "  ss not available; skipping port check"')
    add("fi")
    add("")

    # ---- optional backup ----
    if do_backup:
        backup_paths = " ".join(shlex.quote(relpath) for relpath, _ in files)
        add('echo "=== backup existing config ==="')
        add('if eval cd "$REMOTE_DIR" 2>/dev/null; then')
        add("    TS=$(date +%Y%m%d-%H%M%S)")
        add(f"    for f in {backup_paths}; do")
        add('        if [ -f "$f" ]; then')
        # A backup is the operator's own copy, and .env's holds secrets: owner-only.
        add('            (umask 077 && cp "$f" "$f.bak-$TS") || { echo "  FAIL: could not back up $f"; exit 20; }')
        add('            echo "  backed up $f -> $f.bak-$TS"')
        add("        fi")
        add("    done")
        add("else")
        add('    echo "  (first deploy; nothing to back up)"')
        add("fi")
        add("")

    # ---- file uploads via base64 heredocs ----
    add('echo "=== push files (base64 over the existing ssh) ==="')
    # Without this check a directory that can't be made or entered sends the
    # files, .env included, to the login directory instead.
    add(
        'eval mkdir -p "$REMOTE_DIR" "$REMOTE_DIR/dynamic" && eval cd "$REMOTE_DIR" || '
        '{ echo "  FAIL: could not create or enter $REMOTE_DIR"; exit 21; }'
    )
    # Overwriting a file keeps its mode, and older deploys left .env and its
    # backups 0644 or 0664: tighten them on every deploy, pushed or not, and
    # before the push, so new contents never sit in a readable file.
    add("for f in .env .env.bak-*; do")
    add('    if [ -f "$f" ]; then chmod 600 "$f" || echo "  WARN: could not chmod 600 $f"; fi')
    add("done")
    for relpath, content in files:
        content_b64 = base64.b64encode(content).decode("ascii")
        eof = f"EDGE_EOF_{secrets.token_hex(8)}"
        # .env holds the DNS provider's API key and the dashboard's credentials:
        # a new one is created owner-only (an existing one was made so above).
        decode = f"base64 -d > {shlex.quote(relpath)}"
        if relpath == ".env":
            decode = f"(umask 077 && {decode})"
        add(f"{decode} <<'{eof}'")
        # base64 output wraps lines automatically; embed verbatim.
        add(content_b64)
        add(eof)
        add(f'echo "  pushed {relpath} ($(wc -c < {shlex.quote(relpath)}) bytes)"')
    add("")

    # ---- compose up ----
    if not no_up:
        add('echo "=== docker compose up -d ==="')
        up = "docker compose up -d --remove-orphans"
        if do_recreate:
            up += " --force-recreate"
        add(f'{up} || {{ echo "  FAIL: docker compose up returned non-zero"; exit 40; }}')
        add("")

    # ---- post-launch ----
    if not no_up:
        add('echo "=== post-launch: container status ==="')
        add("TRAEFIK_ID=$(docker compose ps -q traefik 2>/dev/null)")
        add('if [ -z "$TRAEFIK_ID" ]; then')
        add('    echo "  FAIL: traefik service not found after up -d"')
        add("    docker compose ps -a")
        add("    exit 31")
        add("fi")
        add("NAME=$(docker inspect --format='{{.Name}}' \"$TRAEFIK_ID\" | sed 's|^/||')")
        add("STATUS=$(docker inspect --format='{{.State.Status}}' \"$TRAEFIK_ID\")")
        add('echo "  $NAME: $STATUS"')
        add('echo "  ports: $(docker port "$TRAEFIK_ID" | paste -s -d, -)"')
        add("")

        add('echo "=== post-launch: host listeners ==="')
        add("SUDO_OK=0")
        add('if [ "$WANT_SUDO" = "1" ] && sudo_priv true >/dev/null 2>&1; then SUDO_OK=1; fi')
        add('if [ "$SUDO_OK" = "1" ]; then')
        add("    sudo_priv ss -tlnp '( sport = :80 or sport = :443 )' 2>/dev/null | sed 's/^/  /'")
        add("else")
        add("    ss -tlnp '( sport = :80 or sport = :443 )' 2>/dev/null | sed 's/^/  /'")
        add("fi")
        add("")

        add('echo "=== post-launch: HTTP probes from edge host ==="')
        add('for url in "http://localhost/" "https://localhost/"; do')
        add("    code=$(curl -sk -o /dev/null -w '%{http_code} (%{time_total}s)' --max-time 5 \"$url\" 2>&1)")
        add('    echo "  $url -> ${code:-FAIL}"')
        add("done")
        add("")

        add('echo "=== post-launch: traefik log highlights ==="')
        add(
            'docker logs --tail=200 "$TRAEFIK_ID" 2>&1'
            " | grep -iE 'error|warn|cert|entrypoint|listening|panic|fatal|denied|failed|bind'"
            " | tail -25 | sed 's/^/  /' || true"
        )
        add("")
        add('if [ "$STATUS" != "running" ]; then')
        add('    echo "  FAIL: container is not in running state"')
        add("    exit 32")
        add("fi")
        add("")

    add('echo "=== DEPLOY COMPLETE ==="')
    return "\n".join(lines) + "\n"


def main() -> int:
    """Entry point: parse args, discover tools, set up multiplex master, deploy."""
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument("ssh_target", help="SSH destination, e.g. user@edge-host or host alias from ~/.ssh/config")
    parser.add_argument(
        "--remote-dir",
        default="~/site-edge",
        help="remote directory, relative to the remote home or with a quoted ~ (default: %(default)s)",
    )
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
    parser.add_argument(
        "--no-sudo",
        action="store_true",
        help="don't try sudo on the remote (less detail in port-conflict diagnostics). "
        "Default: feeds the SSH password to 'sudo -S' on the remote when available, "
        "or falls back to 'sudo -n' for passwordless sudo configurations.",
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="pass --force-recreate to 'docker compose up -d' so the traefik "
        "container is rebuilt even if its compose config hasn't changed. Use when "
        "an already-running container is in a stuck / restarting / exited state - "
        "plain 'up -d' would leave it alone.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to a deploy config file (.toml / .json / .yaml) that supplies "
        "interview answers non-interactively. Errors if the path doesn't exist. "
        "If omitted, auto-detects config.{yaml,yml,toml,json} next to deploy.py. "
        "Schema documented in the README 'TLS / Let's Encrypt' section. Any "
        "field missing from the config still falls back to the interactive prompt.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Local .env whose variables (DNS provider credentials and other secrets) are "
        "merged into the pushed .env. Default: .env next to deploy.py. Lets the instance "
        "keep its secrets outside this repo.",
    )
    parser.add_argument(
        "--render-only",
        type=Path,
        default=None,
        metavar="DIR",
        help="Render docker-compose.yml and dynamic/routes.yml into DIR and stop: no SSH, "
        "nothing pushed. The .env is not written. Use it to diff a deploy against the server.",
    )
    args = parser.parse_args()
    if args.env_file is not None and not args.env_file.exists():
        parser.error(f"--env-file {args.env_file} does not exist")

    if args.render_only is not None:
        print(f"\nRendering edge files into {args.render_only} (no SSH)\n")
    else:
        print(f"\nDeploying edge -> {args.ssh_target}:{args.remote_dir}\n")

    # Config resolution: explicit --config wins (and errors on missing); else
    # auto-detect config.{yaml,yml,toml,json} next to this script. The names
    # are .gitignored, so a present file means "use me" - picking it up
    # silently would be too magical, so we print a banner.
    config: dict = {}
    config_path: Path | None = args.config
    if config_path is None:
        for name in ("config.yaml", "config.yml", "config.toml", "config.json"):
            candidate = HERE / name
            if candidate.exists():
                config_path = candidate
                print(f"  Auto-detected config: {candidate} (override with --config or delete to disable)")
                break
    if config_path is not None:
        config = load_config(config_path) or {}
        if args.config is not None:
            print(f"  Loaded config: {config_path}")
        print()

    if args.render_only is not None:
        return _deploy(args, None, [], [], sudo_password=None, config=config)

    tools = find_tools()
    print("  Discovered toolchain:")
    print(f"    ssh:     {tools.ssh}")
    print(f"    sshpass: {tools.sshpass or '(not found)'}")
    print()

    # Probe whether key / agent auth works. If it does, no prompts at all.
    # If not, prefer sshpass (one prompt total, password fed to every ssh /
    # scp / rsync invocation), falling back to ssh-multiplex (one prompt
    # for the master, then re-prompts on Windows MSYS2 since the slave
    # attach there is broken - see WIN_DIRECT_SLAVE_UNRELIABLE).
    print("  Probing SSH authentication mode (≤15s)…")
    needs_password = not can_connect_without_password(tools.ssh, args.ssh_target, args.identity, args.port)

    ssh_prefix: list[str] = []
    password_file: str | None = None
    sudo_password: str | None = None
    use_master = False

    if not needs_password:
        print("  Key / agent auth works - no password prompts expected.\n")
    elif tools.sshpass:
        print(f"  Password auth needed for {args.ssh_target}; sshpass available.")
        print("  Enter the password ONCE; it'll be auto-fed to every ssh / scp / rsync call.")
        # Verify the password with a test ssh before committing to the full
        # deploy; on sshpass exit 5 (rejected) the helper re-prompts, up to
        # 3 attempts. Saves users from wading through a half-broken deploy
        # caused by a typo'd password.
        verify_sshopts = DEFAULT_SSH_OPTS + ssh_args(args.identity, args.port)
        result = verify_ssh_password(tools.sshpass, tools.ssh, args.ssh_target, verify_sshopts)
        if result is None:
            return 1
        sudo_password, password_file = result
        # password_file stays in native form for the os.unlink() at exit;
        # the path inside the ssh_prefix arg list goes through to_msys_path
        # so MSYS sshpass gets a path it parses cleanly (and so the same
        # ssh_prefix is safe to splice into rsync's `-e` shell argument).
        ssh_prefix = [tools.sshpass, "-f", to_msys_path(password_file)]
        # Keep the password in scope so the remote pre-flight can pipe it
        # to `sudo -S` (matches upload.sh's "we already have the password,
        # feed it" pattern) for definitive port-listener detection without
        # re-prompting. Released when main() returns.
    else:
        print(
            "  Password auth needed but sshpass is not installed. Falling back to\n"
            "  the ssh multiplex master - one prompt for the master, but on Windows\n"
            "  MSYS2 each direct ssh exec will still re-prompt due to the AF_UNIX\n"
            "  slave-attach bug.\n"
            "\n"
            "  For a single-prompt deploy, install sshpass on this machine:\n"
            "    MSYS2 / Git Bash:  pacman -S sshpass\n"
            "    Debian / Ubuntu:   sudo apt-get install sshpass\n"
            "    macOS / Homebrew:  brew install hudochenkov/sshpass/sshpass\n"
            "\n"
            "  Or set up key auth:  ssh-copy-id " + args.ssh_target + "\n",
            file=sys.stderr,
        )
        use_master = not args.no_multiplex
        if use_master and not args.force_multiplex and not ssh_supports_multiplex(tools.ssh):
            print(
                "  Note: local ssh is Windows native OpenSSH; multiplex disabled too.\n"
                "        Use --force-multiplex to override, or run from Git Bash / WSL.\n"
            )
            use_master = False

    mux_socket: str | None = None
    if use_master:
        mux_socket = make_master_socket_path(args.ssh_target, args.port)
        if open_ssh_master(tools.ssh, args.ssh_target, args.identity, args.port, mux_socket):
            print("  SSH master established.\n")
        else:
            print("  SSH master setup failed; falling back to per-command authentication.\n", file=sys.stderr)
            try:
                Path(mux_socket).unlink(missing_ok=True)
            except OSError:
                pass
            mux_socket = None

    # Direct ssh / scp slave commands: only attach to master where it
    # actually helps. With sshpass, master is unnecessary (sshpass already
    # eliminates prompts). On Windows MSYS2 the slave attach is broken
    # for direct exec even when there's a master.
    # mux_socket is kept in native (Windows) form for Python file ops
    # like Path(...).unlink(); convert to MSYS form on the way out to
    # ssh, which on MSYS prefers the /c/... layout for socket paths.
    direct_mux_opts: list[str] = []
    if mux_socket and not WIN_DIRECT_SLAVE_UNRELIABLE:
        direct_mux_opts = ["-o", f"ControlPath={to_msys_path(mux_socket)}"]

    sshopts = DEFAULT_SSH_OPTS + direct_mux_opts + ssh_args(args.identity, args.port)

    try:
        return _deploy(
            args,
            tools,
            ssh_prefix,
            sshopts,
            sudo_password=sudo_password,
            config=config,
        )
    finally:
        if mux_socket is not None:
            close_ssh_master(tools.ssh, args.ssh_target, mux_socket)
            try:
                Path(mux_socket).unlink(missing_ok=True)
            except OSError:
                pass
        if password_file is not None:
            try:
                os.unlink(password_file)
            except OSError:
                pass


def _deploy(
    args: argparse.Namespace,
    tools: SshTools | None,
    ssh_prefix: list[str],
    sshopts: list[str],
    *,
    sudo_password: str | None,
    config: dict,
) -> int:
    """Run the deploy flow: interview locally, then one ssh session does it all.

    The whole remote-side work (pre-flight + backup + file uploads via base64
    heredocs + ``docker compose up -d`` + post-launch checks) goes through
    ONE ``ssh user@host bash -s`` invocation. That's a single auth attempt
    no matter how many remote commands the deploy actually runs, which keeps
    fail2ban / sshguard happy on aggressive servers. The optional log tail
    at the end is a separate ssh (since it's interactive) - adds at most
    one more auth.
    """
    env_text: str | None = None
    routes_text: str | None = None
    # all_resolvers is populated by render_routes() in the non-reuse path;
    # the --reuse path uses reuse_resolvers locally and never reads this.
    # Pre-initialise so type checkers don't flag the unconditional read
    # path with --reuse-vs-not branching.
    all_resolvers: dict[str, tuple[str, str | None]] = {}

    if args.reuse:
        print("--reuse: skipping interview; remote .env and routes.yml will be preserved.")
    else:
        # Each value below is taken from --config first (if present), with
        # the interactive prompt only firing for fields the config didn't
        # cover. Config schema:
        #
        #   acme.email                     -> Let's Encrypt contact email
        #   dev1.host / dev1.url           -> dev1 router target
        #   prod1.host / prod1.url         -> prod1 router target
        #   apache.url                     -> apache backend URL
        #   apache.default_domain          -> rewrite-Host fallback domain ("" = none)
        #   apache.domains                 -> list; each entry may be:
        #                                       "example.com"  (shorthand → main + www. SAN)
        #                                       {main: "x.com", sans: ["a.x.com"]}
        #                                     "-" or empty list -> wide-open catch-all
        #
        # Anything missing falls through to the prompt below; mix and
        # match freely (e.g. config supplies all the routing, you still
        # get prompted for ACME email).
        if not config:
            print("\nInterview (press Enter to accept defaults shown in brackets):\n")
        else:
            print("\nInterview (using --config; prompts appear only for missing values):\n")

        default_email = get_git_email()
        default_dev1_url = f"http://{get_local_ip()}:8080"

        # Heuristic: if the SSH target looks like user@some.domain, use that
        # domain as the default base for dev1 (so dev1.some.domain). prod1
        # and the apache catch-all default to derivations from dev1, so a
        # single edit to the dev1 prompt cascades to the rest.
        ssh_domain = extract_ssh_target_domain(args.ssh_target)
        default_dev1_host = f"dev1.{ssh_domain}" if ssh_domain else None

        acme_email = config_get(config, "acme.email") or prompt("Let's Encrypt contact email", default_email)
        dev1_host = config_get(config, "dev1.host") or prompt(
            "dev1 public hostname (e.g. dev1.example.com)", default_dev1_host
        )
        dev1_url = resolve_url_host(
            normalize_url(config_get(config, "dev1.url") or prompt("dev1 LAN target URL", default_dev1_url))
        )
        prod1_host = config_get(config, "prod1.host") or prompt(
            "prod1 public hostname (e.g. prod1.example.com)", derive_prod1_host(dev1_host)
        )
        prod1_url = resolve_url_host(
            normalize_url(config_get(config, "prod1.url") or prompt("prod1 LAN target URL", "http://192.168.1.51:8080"))
        )

        # TLS mode: http-01 (per-host certs, default) or dns-01-wildcard
        # (DNS challenge for wildcard certs). The interview captures one
        # global default; per-domain overrides come from config.yaml only
        # (apache.domains[].tls_mode / dns_provider). For dns-01-wildcard
        # the user must also supply a dns_provider name (cloudflare,
        # route53, ...) and put the provider's API credentials in .env
        # on the remote; docker-compose.yml's env_file: .env passes them
        # to lego.
        cfg_tls_mode = config_get(config, "acme.tls_mode") or config_get(config, "tls_mode")
        if cfg_tls_mode:
            tls_mode = str(cfg_tls_mode).strip().lower()
        else:
            tls_mode = (
                prompt(
                    "TLS mode (http-01 = per-host certs / dns-01-wildcard = wildcard certs)",
                    "http-01",
                )
                .strip()
                .lower()
            )
        if tls_mode not in ("http-01", "dns-01-wildcard"):
            raise SystemExit(f"Unsupported tls_mode '{tls_mode}'. Use http-01 or dns-01-wildcard.")
        dns_provider: str | None = None
        if tls_mode == "dns-01-wildcard":
            cfg_dns = config_get(config, "acme.dns_provider") or config_get(config, "dns_provider")
            dns_provider = (
                str(cfg_dns).strip()
                if cfg_dns
                else prompt(
                    "DNS provider for ACME DNS-01 (e.g. cloudflare, route53, digitalocean, desec, hetzner)"
                ).strip()
            )

        # Apache catch-all + cert provisioning. The config form supports
        # full per-domain SANs and per-domain (tls_mode, dns_provider)
        # overrides; the interview produces bare strings (which inherit
        # the global tls_mode / dns_provider above).
        cfg_apache_domains = config_get(config, "apache.domains")
        if cfg_apache_domains is not None:
            apache_domains_struct = normalize_apache_domains_config(cfg_apache_domains)
        else:
            apache_default = extract_base_domain(dev1_host) or ""
            apache_input = prompt(
                "apache catch-all domains (comma-separated; covers bare + all subdomains; '-' = any host)",
                apache_default or None,
                blank="-",
            )
            bare = [d.strip() for d in apache_input.split(",") if d.strip()] if apache_input else []
            apache_domains_struct = [
                {"main": d, "sans": [f"www.{d}"], "tls_mode": None, "dns_provider": None} for d in bare
            ]

        apache_url = resolve_url_host(
            normalize_url(config_get(config, "apache.url") or prompt("apache backend URL", "http://127.0.0.1:8080"))
        )

        # Fallback for hosts without DNS. Config can supply "" explicitly
        # to mean "no fallback", or a string to mean that default domain.
        # config_get() reports "" as absent, so read the key directly.
        cfg_apache = config.get("apache")
        if isinstance(cfg_apache, dict) and cfg_apache.get("default_domain") is not None:
            apache_default_domain = cfg_apache["default_domain"] or None
        else:
            sample = apache_domains_struct[0]["main"] if apache_domains_struct else None
            fb_hint = f" (e.g. {sample})" if sample else ""
            apache_default_domain = optional_prompt(
                f"Default domain for hosts without DNS{fb_hint} (blank = 404 these requests)"
            )

        # Resolve dev1 / prod1 cert resolvers from the global default.
        # Per-target overrides aren't supported via the interview; they
        # would require dev1.tls_mode / dev1.dns_provider / prod1.tls_mode
        # / prod1.dns_provider in config.yaml. Add those here when needed.
        dev1_resolver = resolver_name(tls_mode, dns_provider)
        prod1_resolver = resolver_name(tls_mode, dns_provider)

        # Pull DNS provider secrets (Cloudflare token, Namecheap key,
        # ZoneEdit auth token, ...) from a local edge/.env if it
        # exists. Anything defined locally takes precedence over the
        # rendered ACME_EMAIL/TRAEFIK_DASHBOARD_AUTH defaults.
        local_env_path = args.env_file or HERE / ".env"
        env_text = render_env(acme_email, local_env_path=local_env_path)
        if local_env_path.exists():
            print(f"  Merging local {local_env_path.name} into pushed .env (gitignored, OK to hold secrets)")
        routes_template = (HERE / "dynamic" / "routes.yml").read_text(encoding="utf-8")
        routes_text, all_resolvers = render_routes(
            routes_template,
            dev1_host=dev1_host,
            dev1_url=dev1_url,
            dev1_resolver=dev1_resolver,
            prod1_host=prod1_host,
            prod1_url=prod1_url,
            prod1_resolver=prod1_resolver,
            apache_url=apache_url,
            apache_default_domain=apache_default_domain,
            apache_domains_struct=apache_domains_struct,
            default_tls_mode=tls_mode,
            default_dns_provider=dns_provider,
        )

        print("\nRendered .env (values hidden):")
        for line in mask_env_lines(env_text):
            print(f"  {line}")
        print("\nRouter / service summary:")
        print(f"  dev1            {dev1_host}  ->  {dev1_url}    [resolver: {dev1_resolver}]")
        print(f"  prod1           {prod1_host}  ->  {prod1_url}    [resolver: {prod1_resolver}]")
        if apache_domains_struct:
            for d in apache_domains_struct:
                tm, dp = effective_tls_for_entry(d, tls_mode, dns_provider)
                rname = resolver_name(tm, dp)
                provider_suffix = f" via {dp}" if tm == "dns-01-wildcard" else ""
                print(
                    f"  apache          {d['main']} (+subdomains)  ->  {apache_url}"
                    f"    [resolver: {rname}{provider_suffix}]"
                )
                if d.get("sans"):
                    print(f"                    cert SANs: {', '.join(d['sans'])}")
        else:
            print(f"  apache          ANY HOST (catch-all, no auto-provisioned certs)  ->  {apache_url}")
        if apache_default_domain:
            print(f"  apache-default  unmatched hosts  ->  rewrite Host: {apache_default_domain}  ->  {apache_url}")
        else:
            print("  apache-default  unmatched hosts  ->  Traefik 404 (no fallback)")
        print(f"\n  Cert resolvers in docker-compose.yml: {', '.join(all_resolvers.keys())}")
        if any(tm == "dns-01-wildcard" for tm, _ in all_resolvers.values()):
            print("  (DNS-01 resolvers need each provider's env vars in .env on the remote)")

        if config:
            # Skip the confirmation prompt when --config supplied - non-
            # interactive runs (CI, scripted re-deploys) shouldn't block
            # on a y/N. The summary above is still printed for the log.
            print(f"\nProceeding with --config (non-interactive); pushing to {args.ssh_target}:{args.remote_dir}.")
        elif not confirm(f"Push to {args.ssh_target}:{args.remote_dir} ?"):
            print("Aborted.")
            return 1

    # Assemble the file payload in memory. No staging dir / no rsync /
    # no scp - the unified bash script base64-decodes each file directly
    # into place on the remote, all inside the single ssh session.
    #
    # docker-compose.yml is rendered through render_compose() so the ACME
    # challenge marker becomes one resolver block per distinct
    # (tls_mode, dns_provider) tuple referenced by any router. With
    # --reuse we reconstruct the resolver set from the on-disk config
    # alone (the interview is skipped, so per-domain overrides come
    # straight from config.apache.domains[].tls_mode/dns_provider).
    if args.reuse:
        reuse_tls_mode = (
            str(config_get(config, "acme.tls_mode") or config_get(config, "tls_mode") or "http-01").strip().lower()
        )
        reuse_dns_provider_raw = config_get(config, "acme.dns_provider") or config_get(config, "dns_provider")
        reuse_dns_provider = str(reuse_dns_provider_raw).strip() if reuse_dns_provider_raw else None
        # Walk apache.domains to capture per-entry overrides; dev1/prod1
        # fall back to the global default. Empty config = single default
        # resolver.
        specs: list[tuple[str, str | None]] = [(reuse_tls_mode, reuse_dns_provider)]
        for entry in normalize_apache_domains_config(config_get(config, "apache.domains")):
            specs.append(effective_tls_for_entry(entry, reuse_tls_mode, reuse_dns_provider))
        reuse_resolvers = collect_resolvers(specs)
        compose_text = render_compose(
            (HERE / "docker-compose.yml").read_text(encoding="utf-8"),
            resolvers=reuse_resolvers,
        )
    else:
        compose_text = render_compose(
            (HERE / "docker-compose.yml").read_text(encoding="utf-8"),
            resolvers=all_resolvers,
        )

    files: list[tuple[str, bytes]] = [
        ("docker-compose.yml", compose_text.encode("utf-8")),
        ("README.md", (HERE / "README.md").read_bytes()),
    ]
    if not args.reuse:
        assert env_text is not None and routes_text is not None
        files += [
            (".env", env_text.encode("utf-8")),
            ("dynamic/routes.yml", routes_text.encode("utf-8")),
        ]
    else:
        # --reuse skips the interview, but if the user keeps secrets in
        # the local edge/.env we still want to push it so updates to
        # DNS provider tokens etc. land on the remote without manual scp.
        # No interview = no rendered ACME_EMAIL header, so push the local
        # file verbatim. If there's no local .env we leave the remote
        # alone (current --reuse behavior).
        reuse_local_env = args.env_file or HERE / ".env"
        if reuse_local_env.exists():
            print(f"  --reuse: pushing local {reuse_local_env.name} verbatim to refresh remote secrets")
            files.append((".env", reuse_local_env.read_bytes()))

    if args.render_only is not None:
        out = args.render_only
        for rel, data in files:
            if rel in (".env", "README.md"):
                continue
            target = out / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            print(f"  wrote {target}")
        return 0

    assert tools is not None, "SSH tools are discovered for every run that pushes"
    script = build_unified_deploy_script(
        remote_dir=args.remote_dir,
        sudo_password=sudo_password,
        use_sudo=not args.no_sudo,
        files=files,
        do_backup=True,
        do_recreate=args.recreate,
        no_up=args.no_up,
    )

    print("\nRunning unified deploy (single ssh session)...\n")
    rc = run_streaming_ssh(
        [*ssh_prefix, tools.ssh, *sshopts, args.ssh_target, "bash", "-s"],
        script,
    )

    if rc == 10:
        print("\n  docker missing on remote.", file=sys.stderr)
        print(DOCKER_INSTALL_HELP, file=sys.stderr)
        return 1
    if rc == 11:
        print("\n  docker compose plugin missing on remote.", file=sys.stderr)
        print(DOCKER_INSTALL_HELP, file=sys.stderr)
        return 1
    if rc == 12:
        print("\n  docker daemon socket not accessible by this user.", file=sys.stderr)
        print(DOCKER_ACCESS_HELP, file=sys.stderr)
        return 1
    if rc == 13:
        print(file=sys.stderr)
        print(PORT_CONFLICT_HELP, file=sys.stderr)
        # remediation hints inferred from the streamed output were already
        # printed inline by the bash side; nothing more to add here unless
        # we want to re-print apache/nginx-specific blocks.
        return 1
    if rc == 20:
        print(
            "\n  A remote file could not be backed up, so nothing was pushed.\n"
            f"  Check free space and permissions in {args.remote_dir} on the remote.",
            file=sys.stderr,
        )
        return 1
    if rc == 21:
        print(
            f"\n  The remote directory {args.remote_dir} could not be created or entered, so nothing was pushed.\n"
            "  Check the path and its permissions. A leading ~ must reach the server unexpanded:\n"
            "  quote it (--remote-dir '~/dir'), or give a path relative to the remote home (--remote-dir dir).",
            file=sys.stderr,
        )
        return 1
    if rc == 31:
        print(
            "\n  Traefik service was not found after 'docker compose up -d'.\n"
            f"  Try: ssh {args.ssh_target} 'cd {args.remote_dir} && docker compose down && docker compose up -d'",
            file=sys.stderr,
        )
        return 1
    if rc == 32:
        print(
            "\n  Traefik container is present but not in 'running' state.\n"
            "  The filtered log block above should show the cause.",
            file=sys.stderr,
        )
        return 1
    if rc == 40:
        print("\n  docker compose up -d returned non-zero - see output above.", file=sys.stderr)
        return 1
    if rc == 255:
        print(
            "\n  ssh transport-level failure during the unified deploy.\n"
            "  Causes: ISP / fail2ban / network blip. Verify SSH manually:\n"
            f"    ssh {args.ssh_target} true",
            file=sys.stderr,
        )
        return 1
    if rc != 0:
        print(f"\n  Unified deploy script exited with rc={rc}.", file=sys.stderr)
        return 1

    if args.no_up:
        print("\nFiles pushed; bring-up skipped (--no-up). To start the stack:")
        print(f"  ssh {args.ssh_target} 'cd {args.remote_dir} && docker compose up -d'")
        return 0

    if args.no_logs:
        return 0

    print("\nDeploy finished. Following the live Traefik log, which runs until you press Ctrl-C.")
    print("Ctrl-C stops only this view; Traefik keeps running. Pass --no-logs to skip it.\n")
    try:
        subprocess.run(
            [
                *ssh_prefix,
                tools.ssh,
                *sshopts,
                args.ssh_target,
                f"cd {args.remote_dir} && docker compose logs -f --tail=50 traefik",
            ],
            check=False,
        )
    except KeyboardInterrupt:
        pass
    finally:
        repair_console_output()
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
