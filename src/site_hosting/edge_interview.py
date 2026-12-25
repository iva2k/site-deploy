from __future__ import annotations

import argparse

from . import resource
from .edge_records import LOCAL
from .edge_render import (
    APACHE_URL_DEFAULT,
    config_get,
    derive_prod1_host,
    effective_tls_for_entry,
    extract_base_domain,
    extract_ssh_target_domain,
    get_git_email,
    get_local_ip,
    mask_env_lines,
    normalize_apache_domains_config,
    normalize_url,
    render_env,
    render_routes,
    resolve_url_host,
    resolver_name,
)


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


def ask_yes(label: str, *, default: bool) -> bool:
    """Ask a yes/no question; Enter gives ``default``, and no input at all (EOF) means no."""
    try:
        raw = input(f"{label} {'[Y/n]' if default else '[y/N]'} ").strip().lower()
    except EOFError:
        print()
        return False
    return default if not raw else raw in ("y", "yes")


def interview(args: argparse.Namespace, config: dict):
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
        normalize_url(
            config_get(config, "prod1.url") or prompt("prod1 LAN target URL", "http://192.168.1.51:8080")
        )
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
        normalize_url(config_get(config, "apache.url") or prompt("apache backend URL", APACHE_URL_DEFAULT))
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
    local_env_path = args.env_file or LOCAL / ".env"
    env_text = render_env(acme_email, local_env_path=local_env_path)
    if local_env_path.exists():
        print(f"  Merging local {local_env_path.name} into pushed .env (gitignored, OK to hold secrets)")
    routes_template = (resource("edge") / "dynamic" / "routes.yml").read_text(encoding="utf-8")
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

    if not args.diff_only:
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

    return env_text, routes_text, all_resolvers
