from __future__ import annotations

import ipaddress
import json
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

APACHE_URL_DEFAULT = "http://127.0.0.1:880"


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


def effective_tls_for_entry(
    entry, default_tls_mode: str, default_dns_provider: str | None
) -> tuple[str, str | None]:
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
        parts.append(
            f'      - "--certificatesresolvers.{name}.acme.email=${{ACME_EMAIL:?set ACME_EMAIL in .env}}"'
        )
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
        .replace(APACHE_URL_DEFAULT, apache_url)
        .replace("    # __APACHE_ROUTERS__", apache_routers_replacement)
        .replace("    # __APACHE_FALLBACK_ROUTER__", fb_router)
        .replace("  # __APACHE_FALLBACK_MIDDLEWARE__", fb_mw)
    )
    return rendered, all_resolvers
