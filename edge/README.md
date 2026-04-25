# LAN Edge Router (Traefik)

Reverse-proxies named subdomains from the public internet to machines on the LAN, with automatic Let's Encrypt certificates. This stack is independent of [../docker/](../docker/) — it sits in front of any number of LAN hosts (Blondie or otherwise) and is the only component that needs the router's port forwards.

## Topology

```text
Internet
   │
   ▼
[ Router ]  NAT :80 / :443  ───►  [ LAN edge host running this stack ]
                                          │  (file provider routes)
                                          ├──► dev1.<base>  →  192.168.x.50:8080  (dev laptop, poetry run)
                                          └──► prod1.<base> →  192.168.x.51:8080  (dev desktop, Blondie container)
```

Each LAN target listens on plain HTTP at `:8080`. Traefik terminates TLS at the edge and forwards plain HTTP over the LAN.

## Prerequisites

* **Router**: forward `80/tcp` and `443/tcp` to the LAN edge host. Both are required: `:443` for traffic, `:80` for the ACME HTTP-01 challenge.
* **DNS**: an A record per subdomain pointing at the router's public IP. Either:
  * `dev1.example.com` → `<public IP>`, `prod1.example.com` → `<public IP>` (per-host A records), or
  * `*.example.com` → `<public IP>` (wildcard, easier when you add more subdomains).
* **LAN target IPs**: pin the laptop and desktop to stable LAN addresses (DHCP reservation, static IP, or mDNS hostname like `laptop.local`).
* **Docker** on the edge host.

## Setup

### Option A — Remote deploy via [`deploy.py`](deploy.py) (recommended)

Run the helper from your workstation; it interviews you for the site-specific values, renders a patched copy of these files into a temp directory, and pushes them to the edge host over SSH:

```bash
python lan-edge/deploy.py user@edge-host
# or, if your ~/.ssh/config has a host alias:
python lan-edge/deploy.py edge-host
```

Useful flags:

| Flag                     | Purpose                                                                       |
| :----------------------- | :---------------------------------------------------------------------------- |
| `--remote-dir <path>`    | Install location on the server (default `~/blondie-edge`).                    |
| `-i <key>` / `-p <port>` | SSH identity / port overrides (forwarded to ssh + scp).                       |
| `--reuse`                | Skip interview; keep remote `.env` and `routes.yml`. Pushes compose + README. |
| `--no-up`                | Push files only; don't run `docker compose up -d`.                            |
| `--no-logs`              | Bring up the stack but don't tail Traefik logs.                               |
| `--no-multiplex`         | Disable SSH connection multiplexing (one auth prompt per ssh/scp command).    |
| `--force-multiplex`      | Force multiplexing even when auto-disabled (Windows native OpenSSH).          |

By default the script opens one SSH master connection (via OpenSSH `ControlMaster`) and every subsequent `ssh` / `scp` invocation reuses it through a control socket in a temp dir. With password or 2FA auth this means **one** prompt for the whole deploy instead of one per command. The master is closed (`ssh -O exit`) when the script finishes; if it crashes, `ControlPersist=600` reaps the socket after 10 minutes.

Multiplexing is **auto-disabled when the local ssh binary is Windows native OpenSSH** (banner `OpenSSH_for_Windows_*`, the `ssh.exe` shipped with Windows 10/11). That version fails subsequent commands with `getsockname failed: Not a socket`. The script detects it via `ssh -V` and falls back silently with a one-line note. Run from Git Bash / WSL / Cygwin (banner `OpenSSH_*` without the `_for_Windows` suffix) to keep multiplexing, or pass `--force-multiplex` if your specific build of Windows OpenSSH happens to handle it correctly.

The script asks for: Let's Encrypt email, `dev1` public hostname + LAN target URL, `prod1` public hostname + LAN target URL. It writes `.env` (only `ACME_EMAIL` is set; dashboard auth stays empty) and replaces the placeholder hostnames / URLs in `dynamic/routes.yml` before pushing.

Before pushing, the script checks that `docker` and `docker compose` are usable on the remote. If either is missing it prints distro-specific install instructions (Debian/Ubuntu, RHEL/Fedora, Arch, plus the universal `get.docker.com` one-liner) and aborts.

Existing remote configs are backed up to `<file>.bak-YYYYmmdd-HHMMSS` before being overwritten — re-deploying never silently destroys hand edits.

To re-deploy preserving the on-server `.env` and `routes.yml` (e.g. just to push an updated `docker-compose.yml` or restart the stack), use `--reuse`:

```bash
python lan-edge/deploy.py user@edge-host --reuse
```

### Option B — Manual setup on the edge host

1. Copy this directory to the host (e.g. `scp -r lan-edge/ user@edge-host:~/blondie-edge`).
2. Copy `.env.example` to `.env` and set `ACME_EMAIL`.
3. Edit [`dynamic/routes.yml`](dynamic/routes.yml):
   * Replace `dev1.example.com` / `prod1.example.com` with your real `Host(...)` rules.
   * Replace the placeholder LAN URLs with your actual laptop and desktop addresses.
4. Bring it up:

   ```bash
   docker compose up -d
   docker compose logs -f traefik
   ```

   The first request to each subdomain triggers a Let's Encrypt cert issuance over HTTP-01. Watch the logs for `Register...` / `obtained certificates`.

5. Verify:

   ```bash
   curl -I https://dev1.example.com/
   curl -I https://prod1.example.com/
   ```

   `200 OK` from each LAN target means end-to-end works.

## Running the LAN targets

### dev1 — dev laptop running Blondie from a poetry checkout

```bash
# In your Blondie clone on the laptop
poetry run blondie run --no-ssl --port 8080
```

The laptop must be reachable from the edge host at the IP / hostname configured in `dynamic/routes.yml`. When the laptop is offline Traefik returns `502`/`503` for `dev1` — `prod1` keeps working.

### prod1 — dev desktop running the Blondie Docker image

```bash
# On the desktop (any of the standard run forms — the image already binds plain HTTP at 8080)
docker run -d --name blondie --restart always \
  -v ~/.blondie-private:/root/.blondie \
  -v ~/blondie-workspaces:/workspaces \
  -p 8080:8080 \
  blondie:latest
```

See [../docs/DEPLOY.md](../docs/DEPLOY.md) for the full Blondie operations flow.

## Coexisting with an Existing LAMP Server

If the edge host already runs LAMP (Apache on `:80` / `:443`) serving a bare domain like `example.com`, two layouts work. Pick one — they're mutually exclusive.

### Option 1 — Apache stays the edge; proxy subdomains via mod_proxy (least disruptive)

Apache continues to own `:80` / `:443` and serves `example.com`. Add one Apache vhost per subdomain that proxies to the LAN target. Certbot's Apache plugin issues + manages the TLS certs. **Traefik / docker-compose / [`deploy.py`](deploy.py) are unused in this layout** — Apache is doing all the proxying and TLS work.

1. Enable required modules:

   ```bash
   sudo a2enmod proxy proxy_http ssl rewrite headers
   sudo systemctl reload apache2
   ```

2. Drop the example vhost configs into Apache (rename and edit hostnames + target URLs):

   ```bash
   sudo cp lan-edge/apache/dev1.example.com.conf  /etc/apache2/sites-available/dev1.<your-domain>.conf
   sudo cp lan-edge/apache/prod1.example.com.conf /etc/apache2/sites-available/prod1.<your-domain>.conf
   sudo $EDITOR /etc/apache2/sites-available/dev1.<your-domain>.conf
   sudo $EDITOR /etc/apache2/sites-available/prod1.<your-domain>.conf
   sudo a2ensite dev1.<your-domain>.conf prod1.<your-domain>.conf
   sudo apachectl configtest && sudo systemctl reload apache2
   ```

3. Provision Let's Encrypt certs (one shot per subdomain, certbot rewrites the vhosts in place to add `:443` versions and HTTP→HTTPS redirects):

   ```bash
   sudo certbot --apache -d dev1.<your-domain> -d prod1.<your-domain>
   ```

   Renewal runs from the system certbot timer (`systemctl list-timers certbot`).

See [apache/dev1.example.com.conf](apache/dev1.example.com.conf) and [apache/prod1.example.com.conf](apache/prod1.example.com.conf) for the full vhost templates with comments.

### Option 2 — Traefik becomes the edge; LAMP listens on an internal port

Traefik takes `:80` / `:443`. Apache moves to a non-standard internal port (e.g. `127.0.0.1:8081`, plain HTTP) and Traefik routes the bare domain to it. TLS lifecycle for **all** hostnames is handled in one place by Traefik instead of split between certbot and Traefik.

1. Move Apache off `:80` / `:443`. Edit `/etc/apache2/ports.conf`:

   ```apache
   # Was: Listen 80 + Listen 443
   Listen 127.0.0.1:8081
   ```

   Disable any `:443` vhost (Apache no longer terminates TLS):

   ```bash
   sudo a2dissite default-ssl
   ```

   Edit your existing LAMP vhost so the opening tag uses `*:8081` (or `127.0.0.1:8081`). Then:

   ```bash
   sudo apachectl configtest && sudo systemctl reload apache2
   ```

2. Uncomment the `lamp` router and service blocks in [`dynamic/routes.yml`](dynamic/routes.yml) and replace `example.com` with your bare domain. Add extra `Host(...)` clauses for `www.` or other aliases. The Traefik file provider hot-reloads on save.

3. Verify all three routes:

   ```bash
   curl -I https://example.com/         # → LAMP via Traefik
   curl -I https://dev1.example.com/    # → laptop via Traefik
   curl -I https://prod1.example.com/   # → desktop via Traefik
   ```

Trade-off vs. Option 1: any LAMP code that hardcodes `:80` / `:443` breaks until updated, and Apache loses direct access to client IPs (it now sees Traefik's container IP — read `X-Forwarded-For` instead).

## Adding more targets

Append a router + service pair under `http.routers` / `http.services` in [`dynamic/routes.yml`](dynamic/routes.yml). Traefik picks up the change without a restart. Naming convention `<role><n>` (e.g. `dev2`, `prod2`, `staging1`) keeps the file scannable.

## Optional: Traefik dashboard

The dashboard router in `dynamic/routes.yml` is commented out. To enable:

1. Generate a basic-auth user:

   ```bash
   htpasswd -nb admin <password>
   ```

2. Paste the output into `TRAEFIK_DASHBOARD_AUTH` in `.env`, escaping every `$` as `$$`.
3. Uncomment the `dashboard` router and `dashboard-auth` middleware blocks in `dynamic/routes.yml` and set the host rule to your chosen subdomain (e.g. `edge.example.com`).
4. Add the matching DNS record and `docker compose up -d` to reload.

## Troubleshooting

* **ACME fails with `unable to obtain authorization`** — `:80` is not actually reaching the edge host. Check the router forward and that nothing else (modem, ISP) is intercepting `:80`.
* **`404 page not found`** — the request hostname doesn't match any router rule. Check `Host(...)` values and DNS.
* **`Bad Gateway` (502)** — Traefik can't reach the LAN target. Check the target is up, listening on the configured port, and reachable from the edge host (`curl http://<lan-ip>:8080/` from the edge host).
* **Cert renewal questions** — `letsencrypt/acme.json` lives in the `traefik-letsencrypt` named volume. Back it up with `docker run --rm -v lan-edge_traefik-letsencrypt:/data alpine tar czf - /data > acme-backup.tgz` if you want to preserve issued certs across host moves.
