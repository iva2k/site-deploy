# LAN Edge Router (Traefik)

Reverse-proxies named subdomains from the public internet to machines on the LAN, with automatic Let's Encrypt certificates. Standalone stack — sits in front of any number of LAN hosts and is the only component that needs the router's port forwards.

## Topology

```text
Internet
   │
   ▼
[ Router ]  NAT :80 / :443  ───►  [ LAN edge host running this stack ]
                                          │  (file provider routes)
                                          ├──► dev1.<base>  →  192.168.x.50:8080  (any LAN host)
                                          └──► prod1.<base> →  192.168.x.51:8080  (any LAN host)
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
| `--no-rsync`             | Don't use rsync for the file push; fall back to per-file scp.                 |

### Tooling discovery

On startup the script locates `rsync`, `ssh`, `scp` and prints what it picked, using discovery heuristics:

1. Look for `rsync` on PATH.
2. If found, take `ssh` and `scp` from the **same directory** as rsync — this matters on Windows because MSYS2 / Cygwin / Git-Bash all ship rsync alongside their own ssh, and "ssh next to rsync" reliably picks the toolchain-correct binary instead of whatever's first on PATH (often the broken Windows-native OpenSSH).
3. If rsync isn't found, fall back to PATH lookup for `ssh` and `scp`.
4. The same `ssh` is used for both the multiplex master and every other ssh / scp / rsync invocation — keeping `master` and `transport` ssh in sync avoids incompatibility problems.

### File transfer: rsync (default) vs. scp

When rsync is found and `--no-rsync` isn't passed, the script pushes the whole staging directory in **one** rsync invocation (`-az --mkpath --info=progress2`) — faster, single round trip, automatic remote directory creation, progress bar. With multiplexing active it injects `-O proxy` into the ssh transport (`-e "<ssh> ... -O proxy"`), the [Win32-OpenSSH multiplex workaround](https://github.com/PowerShell/Win32-OpenSSH/issues/405) — harmless on Linux / macOS.

When rsync isn't available (or `--no-rsync` is set), the script falls back to per-file `scp` plus an explicit `ssh ... mkdir -p` for the remote `dynamic/` directory.

### SSH connection multiplexing

The script opens one SSH master connection (via OpenSSH `ControlMaster`) and every subsequent `ssh` / `scp` / `rsync` invocation reuses it through a control socket in a temp dir. With password or 2FA auth this means **one** prompt for the whole deploy instead of one per command. The master is closed (`ssh -O exit`) when the script finishes; if it crashes, `ControlPersist=600` reaps the socket after 10 minutes.

Multiplexing is **auto-disabled when the local ssh binary is Windows native OpenSSH** (banner `OpenSSH_for_Windows_*`, the `ssh.exe` shipped with Windows 10/11). That version fails subsequent commands with `getsockname failed: Not a socket`. The script detects it via `ssh -V` and falls back silently with a one-line note. Run from Git Bash / WSL / Cygwin (banner `OpenSSH_*` without the `_for_Windows` suffix) to keep multiplexing, or pass `--force-multiplex` if your specific build of Windows OpenSSH happens to handle it correctly.

If the master probe fails for any other reason (specific server quirks, broken MSYS2 build, etc.) the script falls back to per-command auth automatically and continues — no need to abort and retry.

The script asks for: Let's Encrypt email, `dev1` public hostname + LAN target URL, `prod1` public hostname + LAN target URL. It writes `.env` (only `ACME_EMAIL` is set; dashboard auth stays empty) and replaces the placeholder hostnames / URLs in `dynamic/routes.yml` before pushing.

**Smart defaults during the interview:**

* The Let's Encrypt email is pre-filled from `git config --get user.email` if set.
* The `dev1` LAN target URL is pre-filled with the local machine's outbound LAN IP (`http://<your-ip>:8080`) — handy when the script is run from the dev laptop itself.
* LAN target URLs accept hostnames as well as IPs. The script resolves hostnames locally (using your machine's `/etc/hosts`, mDNS, NetBIOS, and DNS) and writes the resulting IP into `dynamic/routes.yml`. The Traefik container can't always resolve LAN-only names, so this saves a class of "container can't reach target" failures. `localhost` is special-cased to your LAN IP since it would otherwise mean the Traefik container itself.

**Remote pre-flight checks:** before pushing, the script verifies docker + the compose plugin (and prints distro-specific install hints if missing), then probes `/dev/kvm` and prints info on enabling KVM if it's missing — needed for Docker Desktop on Linux, firecracker, kata-containers, or nested VMs (informational only; plain Docker Engine works without it).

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

Each LAN target just needs to listen on plain HTTP at the port wired into `dynamic/routes.yml` (8080 by default). Traefik terminates TLS at the edge and forwards plain HTTP over the LAN.

### dev1, prod1, … on the LAN

* Pick a stable address for the host (DHCP reservation, static IP, or mDNS hostname like `laptop.local`) and put the URL in `dynamic/routes.yml`.
* Bind the service on plain HTTP at the chosen port. Anything that speaks HTTP works — a dev server, a containerised app, a static-file server, etc.
* When a target is offline, Traefik returns `502` / `503` for that hostname while the others keep working.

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

### Option 2 — Traefik becomes the edge; Apache listens on an internal port

Traefik takes `:80` / `:443` and routes everything (bare domain, every subdomain matched by your wildcard A record, every other domain pointed at this host) to Apache via the `apache` catch-all router in [`dynamic/routes.yml`](dynamic/routes.yml). TLS lifecycle for **all** hostnames is handled in one place by Traefik via Let's Encrypt — no per-vhost certbot calls needed.

The shipped [`docker-compose.yml`](docker-compose.yml) already runs Traefik with `network_mode: host`, which means Traefik can reach Apache on the host's loopback directly — Apache stays on `127.0.0.1:8080` (loopback-only, not exposed to the LAN), no `extra_hosts` mapping needed.

1. Move Apache off `:80` / `:443`. Edit `/etc/apache2/ports.conf`:

   ```apache
   # Was: Listen 80 + Listen 443
   Listen 127.0.0.1:8080
   ```

   Disable any `:443` vhost (Apache no longer terminates TLS — Traefik does):

   ```bash
   sudo a2dissite default-ssl
   ```

   Edit your existing vhosts so opening tags use `*:8080` (or `127.0.0.1:8080`). Then:

   ```bash
   sudo apachectl configtest && sudo systemctl reload apache2
   ```

2. The `apache` catch-all router and service in [`dynamic/routes.yml`](dynamic/routes.yml) ship active by default — pointing at `http://127.0.0.1:8080`. If your Apache uses a different port, edit the URL in the `services.apache` block and save (Traefik hot-reloads).

3. Verify routes:

   ```bash
   curl -I https://example.com/                # → Apache (catch-all) via Traefik
   curl -I https://anything.example.com/       # → Apache via Traefik (wildcard A makes any subdomain land here)
   curl -I https://dev1.example.com/           # → laptop via Traefik (specific router wins)
   curl -I https://prod1.example.com/          # → desktop via Traefik
   ```

   First request to a fresh subdomain takes a few seconds while Traefik runs ACME HTTP-01; subsequent requests serve the cached cert.

Trade-offs vs. Option 1:

* Apache loses direct access to remote client IPs — it sees `127.0.0.1` as the source. Read `X-Forwarded-For` / `X-Real-IP` instead (Traefik sets both by default). Add `RemoteIPHeader X-Forwarded-For` plus `mod_remoteip` so Apache logs the real client.
* Any code or `.htaccess` that hardcodes `:80` / `:443` or builds absolute URLs from `SERVER_PORT` may need updating. `mod_remoteip` plus `UseCanonicalName` / `ServerName` directives generally cover this.
* Let's Encrypt rate limits to ~50 certs per registered domain per week. With many subdomains and the per-host cert default, you can hit it in dramatic edge cases — switch to a wildcard cert via DNS-01 if so (commented instructions in the `apache` router block of `routes.yml`).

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
* **Cert renewal questions** — `letsencrypt/acme.json` lives in the `traefik-letsencrypt` named volume. Docker prefixes it with the compose project name (the remote dir basename, e.g. `~/blondie-edge` → `blondie-edge_traefik-letsencrypt`). Find the actual name with:

  ```bash
  docker volume ls --format '{{.Name}}' | grep traefik-letsencrypt
  ```

  Then back it up with `docker run --rm -v <volume-name>:/data alpine tar czf - /data > acme-backup.tgz` to preserve issued certs across host moves.
