# LAN Edge Router (Traefik)

Reverse-proxies named subdomains from the public internet to machines on the LAN, with automatic Let's Encrypt certificates. Standalone stack - sits in front of any number of LAN hosts and is the only component that needs the router's port forwards.

## Caller-supplied servers

Use `--servers FILE` or `--servers -` for JSON in the servers.json format, for example
`{"servers":[{"target":"example","config":"config.yaml"}]}`. Pass a target to select it
or omit it for the group. Explicit command-line settings take precedence. Supplying the
records implies `--no-record`, which also works alone to suppress updates to servers.json.

## Compare with the server

`site-hosting edge diff server --config config.yaml` uses one SSH connection and returns 0 for
identical files, 1 for changes and 2 for an error. Deployment shows this comparison too.
Use `--sites sites.yaml` to supply Apache domains. No live .env is read. Each new deployment
saves only the names of variables in .site-hosting-env-keys. The first comparison on an older
install has no baseline for those names. Manual .env edits are outside this comparison.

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

  Every hostname that gets its cert over HTTP-01 must resolve to this IP, including each `apache.domains` entry and its `www.` SAN. List a parked or forwarded domain only after its DNS points here; until then its challenge fails each time Traefik starts.
* **LAN target IPs**: pin the laptop and desktop to stable LAN addresses (DHCP reservation, static IP, or mDNS hostname like `laptop.local`).
* **Docker** and its compose plugin on the edge host. `deploy.py` sets up the rest of the server, but not these: without them the edge deploy stops at `docker missing` and prints how to install them. On the distros it supports (Debian, Ubuntu, Raspberry Pi OS, Fedora, and RHEL and its rebuilds; not Arch), Docker's own script installs both:

  ```bash
  curl -fsSL https://get.docker.com | sh
  sudo usermod -aG docker $USER    # takes effect at the next login, so at the next deploy
  ```

  The distro's own packages work too on Ubuntu 22.04 and newer (`sudo apt-get install -y docker.io docker-compose-v2`) and on Debian 13 and newer (`sudo apt-get install -y docker.io docker-cli docker-compose`: both only recommend `docker-cli`, which has the `docker` command). Debian 12 has no such package: its `docker-compose` is the old v1, which `docker compose` doesn't find, so use the script there.

## Setup

### Option A - Remote deploy via [`deploy.py`](deploy.py) (recommended)

Run the helper from your workstation. It sets up the server, then interviews you for the site-specific values, renders a patched copy of these files in memory, and pushes them to the edge host over SSH:

```bash
python edge/deploy.py user@edge-host
# or, if your ~/.ssh/config has a host alias:
python edge/deploy.py edge-host
```

Before the edge, it sets up what the server needs, so the same command takes a fresh Debian or Ubuntu server all the way but for one thing: Docker and its compose plugin, which you install first ([Prerequisites](#prerequisites)). It logs in as a user who can sudo, or as root. Each step checks first, so on a server that is already set up it changes nothing and asks nothing:

1. **Key login.** If logging in with a key doesn't work yet, it offers to set it up: it makes `~/.ssh/id_ed25519` (or the `-i` key) if it's missing, then adds the public key to the server's `~/.ssh/authorized_keys` using your password, once. Later runs log in with the key.
2. **The server step** (`--no-server` skips it). It installs the packages that are missing (`apache2 git rsync python3 python3-yaml ca-certificates`) and enables the Apache modules sites use (`headers rewrite remoteip deflate expires`). It moves Apache behind the edge: `Listen 127.0.0.1:880` in `ports.conf`, and its `Listen 80` commented out (with a backup next to the file, restored if `configtest` fails). Then it clones this repo into `/opt/site-hosting`, or updates that clone to the workstation's release after you have read the incoming commits and their diff. Use `--server-ref` to select a different release. Review `site-hosting apache status` before replacing changed files with `sudo site-hosting apache install --reinstall`. It lists what it would change and asks before it changes anything; your sudo password is asked only then. It stops on a clone that has local changes, isn't root-owned, or has diverged.
3. **The edge**, as below (`--server-only` stops before it).

**Every server at once.** A deploy to a named server that succeeds records it in `edge/servers.json`, together with the options it ran with: `-p`, `-i`, `--remote-dir`, `--config`, `--env-file`, `--reuse` and `--no-server`. Then a bare `python edge/deploy.py` deploys every recorded server in turn, each with its own options. It lists them and asks once, skips the live log, carries on past a server that fails, and ends with a summary. It skips a server recorded without a config (one deployed through the interview, or with `--reuse` and no config), and `--list` and the summary say so: a bare run never starts the interview, and `--reuse` without the config would break that server's edge (see `--reuse` below). Deploy such a server by name once with `--config <file>`, and later bare runs include it. Flags you add to the bare command, such as `--no-server` or `--recreate`, apply to every server. Per-server options (`-i`, `-p`, `--remote-dir`, `--config`, `--env-file`) are refused there: deploy that server by name with the new value instead, which updates its record. `--list` shows the records; `user@host --forget` drops one.

`servers.json` holds no secrets. The key, config and `.env` are recorded as paths, never their contents, and no password (SSH or sudo) is written anywhere. It names your servers, so it's gitignored.

Useful flags:

| Flag                     | Purpose                                                                       |
| :----------------------- | :---------------------------------------------------------------------------- |
| `--remote-dir <path>`    | Install location on the server (default `~/site-edge`).                       |
| `-i <key>` / `-p <port>` | SSH identity / port overrides (forwarded to ssh).                             |
| `--reuse`                | Skip interview; keep remote `.env` and `routes.yml`. Pushes compose + README. |
| `--no-server`            | Skip the server step; deploy the edge alone.                                  |
| `--server-only`          | Set up key login and run the server step, then stop.                          |
| `--list`                 | List the servers in `servers.json`, which a bare `deploy.py` deploys.         |
| `--forget`               | Remove the target from `servers.json`.                                        |
| `--no-up`                | Push files only; don't run `docker compose up -d`.                            |
| `--logs`                 | Follow Traefik's log after the deploy, until Ctrl-C. Off by default.          |
| `--no-multiplex`         | Disable SSH connection multiplexing (one auth prompt per ssh command).        |
| `--force-multiplex`      | Force multiplexing even when auto-disabled (Windows native OpenSSH).          |
| `--config <file>`        | Instance config (answers the interview). Default: `config.yaml` next to `deploy.py`. |
| `--env-file <file>`      | Local `.env` with provider secrets, merged into the pushed `.env`. Default: `.env` next to `deploy.py`. |
| `--render-only <dir>`    | Write the rendered `docker-compose.yml` and `dynamic/routes.yml` into `<dir>` and stop: no SSH. Diff them against the server before a deploy. |

**An install in another directory** (older versions of `deploy.py` had a different default) keeps working: pass its directory with `--remote-dir` on every deploy. Quote a leading `~` (`--remote-dir '~/old-edge'`), or the local shell expands it to a local path; a path relative to the remote home (`--remote-dir old-edge`) works too. A deploy that can't create or enter the directory stops before it pushes anything. The directory's name is the compose project's name, so a deploy to the new default would start a second stack beside it, with a new, empty certificate volume that requests every certificate again. While the old stack runs, that deploy stops at the port check, which names the old stack's directory and the `--remote-dir` to pass; once it is stopped, nothing does.

### Tooling discovery

On startup the script locates `ssh` and the optional `sshpass`, and prints what it picked. On Windows, MSYS2 / Cygwin / Git-Bash each ship an `ssh` that works with this script, while the Windows-native OpenSSH is often first on PATH and breaks it. To pick the right one, the script looks for `rsync` on PATH, which those toolchains install next to their own `ssh`, and prefers the tools in that directory. When `rsync` is absent, it uses the first `ssh` and `sshpass` on PATH.

### File transfer

The script sends the files inside the same SSH session that runs the pre-flight checks and `docker compose up -d`: each file is base64-encoded into the remote script and decoded in place. The whole deploy takes one authentication, plus one for the optional log tail.

### SSH connection multiplexing

The script opens one SSH master connection (via OpenSSH `ControlMaster`) and every subsequent `ssh` invocation reuses it through a control socket in a temp dir. With password or 2FA auth this means **one** prompt for the whole deploy instead of one per command. The master is closed (`ssh -O exit`) when the script finishes; if it crashes, `ControlPersist=600` reaps the socket after 10 minutes.

Multiplexing is **auto-disabled when the local ssh binary is Windows native OpenSSH** (banner `OpenSSH_for_Windows_*`, the `ssh.exe` shipped with Windows 10/11). That version fails subsequent commands with `getsockname failed: Not a socket`. The script detects it via `ssh -V` and falls back silently with a one-line note. Run from Git Bash / WSL / Cygwin (banner `OpenSSH_*` without the `_for_Windows` suffix) to keep multiplexing, or pass `--force-multiplex` if your specific build of Windows OpenSSH happens to handle it correctly.

If the master probe fails for any other reason (specific server quirks, broken MSYS2 build, etc.) the script falls back to per-command auth automatically and continues - no need to abort and retry.

The script asks for: Let's Encrypt email, `dev1` public hostname + LAN target URL, `prod1` public hostname + LAN target URL. It writes `.env` (only `ACME_EMAIL` is set; dashboard auth stays empty) and replaces the placeholder hostnames / URLs in `dynamic/routes.yml` before pushing.

**Smart defaults during the interview:**

* The Let's Encrypt email is pre-filled from `git config --get user.email` if set.
* The `dev1` LAN target URL is pre-filled with the local machine's outbound LAN IP (`http://<your-ip>:8080`) - handy when the script is run from the dev laptop itself.
* LAN target URLs accept hostnames as well as IPs. The script resolves hostnames locally (using your machine's `/etc/hosts`, mDNS, NetBIOS, and DNS) and writes the resulting IP into `dynamic/routes.yml`. The Traefik container can't always resolve LAN-only names, so this saves a class of "container can't reach target" failures. `localhost` is special-cased to your LAN IP since it would otherwise mean the Traefik container itself.

**Remote pre-flight checks:** before pushing, the script verifies docker + the compose plugin (and prints distro-specific install hints if missing), notes whether `/dev/kvm` is present (informational only; plain Docker Engine works without it), and checks that `:80` and `:443` are free or held by this edge. If they're held and nothing runs from `--remote-dir`, it stops, and it names the directory of any other edge that runs, with the `--remote-dir` to pass.

Before pushing, the script checks that `docker` and `docker compose` are usable on the remote. If either is missing it prints how to install them (Docker's `get.docker.com` script, and the distro packages for Ubuntu, Debian 13, Fedora and Arch) and aborts.

After the bring-up, the script checks for a few seconds that Traefik stays up. If it stopped or keeps restarting, for example on a bad flag, the deploy shows the errors from its log and fails. Problems that leave Traefik running, such as a certificate that isn't issued, don't fail the deploy: read the log highlights it prints, or follow the log with `--logs`.

Every remote file a deploy overwrites, with or without `--reuse`, is backed up first to `<file>.bak-YYYYmmdd-HHMMSS` - re-deploying never silently destroys hand edits. If a backup fails, the deploy stops before it pushes anything. Backups are readable only by the deploying user, and every deploy sets `.env` and its backups to mode `600`, since they hold the DNS provider's API key and the dashboard's credentials; this also repairs an install whose `.env` an older deploy left readable by every account.

To re-deploy preserving the on-server `.env` and `routes.yml` (e.g. just to push an updated `docker-compose.yml` or restart the stack), use `--reuse`:

```bash
python edge/deploy.py user@edge-host --reuse
```

`--reuse` renders the cert resolvers in `docker-compose.yml` from the local `config.yaml`, so run it from the checkout that holds the config of the last deploy. Without that file it renders only the HTTP-01 resolver, and every DNS-01 domain on the server stops renewing. A local `edge/.env` replaces the remote one in this mode, so it must also set `ACME_EMAIL`.

### Option B - Manual setup on the edge host

1. Copy this directory to the host (e.g. `scp -r edge/ user@edge-host:~/site-edge`).
2. Copy `.env.example` to `.env`, set `ACME_EMAIL` and `chmod 600 .env`.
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

* **Pin each target to a stable LAN address.** `dynamic/routes.yml` records the *IP* (deploy.py resolves any hostname you enter to its current IP at deploy time), so if DHCP later hands the host a different lease, Traefik will keep forwarding to the old address and the route silently 502s. Pick one of:
  * **DHCP reservation (recommended)** on your router (MAC-pinned lease - host stays on auto-config but always gets the same IP).
  * **Static IP** on the host itself (clearest; survives router reboots and config wipes).
  * **mDNS hostname** like `laptop.local` - only works if the Traefik container can resolve it; deploy.py converts mDNS → IP at render time, so this still pins to whatever IP the host had when you deployed. Re-run deploy.py after the IP changes.
* Bind the service on plain HTTP at the chosen port. Anything that speaks HTTP works - a dev server, a containerised app, a static-file server, etc.
* When a target is offline, Traefik returns `502` / `503` for that hostname while the others keep working.

## Coexisting with an Existing LAMP Server

If the edge host already runs LAMP (Apache on `:80` / `:443`) serving a bare domain like `example.com`, two layouts work. Pick one - they're mutually exclusive.

### Option 1 - Apache stays the edge; proxy subdomains via mod_proxy (least disruptive)

Apache continues to own `:80` / `:443` and serves `example.com`. Add one Apache vhost per subdomain that proxies to the LAN target. Certbot's Apache plugin issues + manages the TLS certs. **Traefik / docker-compose / [`deploy.py`](deploy.py) are unused in this layout** - Apache is doing all the proxying and TLS work.

1. Enable required modules:

   ```bash
   sudo a2enmod proxy proxy_http ssl rewrite headers
   sudo systemctl reload apache2
   ```

2. Drop the example vhost configs into Apache (rename and edit hostnames + target URLs):

   ```bash
   sudo cp edge/apache/dev1.example.com.conf  /etc/apache2/sites-available/dev1.<your-domain>.conf
   sudo cp edge/apache/prod1.example.com.conf /etc/apache2/sites-available/prod1.<your-domain>.conf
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

### Option 2 - Traefik becomes the edge; Apache listens on an internal port

Traefik takes `:80` / `:443` and routes everything (bare domain, every subdomain matched by your wildcard A record, every other domain pointed at this host) to Apache via the `apache` catch-all router in [`dynamic/routes.yml`](dynamic/routes.yml). TLS lifecycle for **all** hostnames is handled in one place by Traefik via Let's Encrypt - no per-vhost certbot calls needed.

The shipped [`docker-compose.yml`](docker-compose.yml) already runs Traefik with `network_mode: host`, which means Traefik can reach Apache on the host's loopback directly - Apache stays on `127.0.0.1:880` (loopback-only, not exposed to the LAN), no `extra_hosts` mapping needed.

1. Move Apache off `:80` / `:443`. Edit `/etc/apache2/ports.conf`:

   ```apache
   # Was: Listen 80 + Listen 443
   Listen 127.0.0.1:880
   ```

   Disable any `:443` vhost (Apache no longer terminates TLS - Traefik does):

   ```bash
   sudo a2dissite default-ssl
   ```

   Edit your existing vhosts so opening tags use `*:880` (or `127.0.0.1:880`). A port below 1024, which only root may
   bind: on a higher one any local account could listen while Apache is stopped and get every site's requests from the
   edge. Then:

   ```bash
   sudo apachectl configtest && sudo systemctl reload apache2
   ```

2. The `apache` catch-all router and service in [`dynamic/routes.yml`](dynamic/routes.yml) ship active by default - pointing at `http://127.0.0.1:880`. If your Apache uses a different port, edit the URL in the `services.apache` block and save (Traefik hot-reloads).

3. Verify routes:

   ```bash
   curl -I https://example.com/                # → Apache (catch-all) via Traefik
   curl -I https://anything.example.com/       # → Apache via Traefik (wildcard A makes any subdomain land here)
   curl -I https://dev1.example.com/           # → laptop via Traefik (specific router wins)
   curl -I https://prod1.example.com/          # → desktop via Traefik
   ```

   First request to a fresh subdomain takes a few seconds while Traefik runs ACME HTTP-01; subsequent requests serve the cached cert.

Trade-offs vs. Option 1:

* Apache loses direct access to remote client IPs - it sees `127.0.0.1` as the source. Read `X-Forwarded-For` / `X-Real-IP` instead (Traefik sets both by default). Add `RemoteIPHeader X-Forwarded-For` plus `mod_remoteip` so Apache logs the real client.
* Any code or `.htaccess` that hardcodes `:80` / `:443` or builds absolute URLs from `SERVER_PORT` may need updating. `mod_remoteip` plus `UseCanonicalName` / `ServerName` directives generally cover this.
* Let's Encrypt rate limits to ~50 certs per registered domain per week. With many subdomains and the per-host cert default, you can hit it in dramatic edge cases - switch to a wildcard cert via DNS-01 if so (commented instructions in the `apache` router block of `routes.yml`).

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

* **ACME fails with `unable to obtain authorization`** - `:80` is not actually reaching the edge host. Check the router forward and that nothing else (modem, ISP) is intercepting `:80`.
* **`404 page not found`** - the request hostname doesn't match any router rule. Check `Host(...)` values and DNS.
* **`Bad Gateway` (502)** - Traefik can't reach the LAN target. Check the target is up, listening on the configured port, and reachable from the edge host (`curl http://<lan-ip>:8080/` from the edge host).
* **Cert renewal questions** - `letsencrypt/acme.json` lives in the `traefik-letsencrypt` named volume. Docker prefixes it with the compose project name (the remote dir basename, e.g. `~/site-edge` → `site-edge_traefik-letsencrypt`). Find the actual name with:

  ```bash
  docker volume ls --format '{{.Name}}' | grep traefik-letsencrypt
  ```

  Then back it up with `docker run --rm -v <volume-name>:/data alpine tar czf - /data > acme-backup.tgz` to preserve issued certs across host moves.

## TLS / Let's Encrypt

Traefik provisions Let's Encrypt certificates automatically. Two modes:

* **HTTP-01 (default)** - per-host certs, one ACME challenge per hostname, served on port 80. Fast to set up, no DNS provider credentials needed, but `:80` must be reachable from the public internet, and you can't get wildcard certs.
* **DNS-01 wildcard** - DNS challenge via your DNS provider's API, gets a single wildcard cert (`*.example.com`) that covers every subdomain. Works even if `:80` is firewalled. Requires an API token from your DNS provider.

`deploy.py` configures both - the `tls_mode` field in the config (or interview prompt) drives the rendering of `docker-compose.yml`'s ACME flags and `dynamic/routes.yml`'s `tls.domains` blocks.

### How HTTP-01 works (the default)

```text
Browser  ─► https://example.com/                                     (TCP/443)
Traefik  ?  /letsencrypt/acme.json knows about example.com cert?
            yes ─► serve cached cert
            no  ─► request new cert from Let's Encrypt:
                     1. POST to LE: "I'm taking on example.com"
                     2. LE: "prove it - serve token at
                            http://example.com/.well-known/acme-challenge/<x>"
                     3. Traefik intercepts that path on :80, serves the
                        token (works *despite* the global :80→:443
                        redirect - Traefik special-cases the ACME path)
                     4. LE fetches the token over HTTP via your DNS A record
                     5. LE issues the cert; Traefik caches it in acme.json
            then ─► serve the freshly-issued cert
```

Each subdomain triggers its own ACME challenge on first hit and gets its own cert. With wildcard DNS (`*.example.com → public IP`) this happens transparently for any subdomain you visit.

### How DNS-01 wildcard works

```text
Browser  ─► https://anything.example.com/                            (TCP/443)
Traefik  ?  cached cert?
            yes ─► serve it
            no  ─► request new cert from Let's Encrypt:
                     1. POST to LE: "I'm taking on *.example.com"
                     2. LE: "prove it - create TXT record
                            _acme-challenge.example.com = <token>"
                     3. lego (Traefik's ACME library) calls your DNS
                        provider's API to create the TXT record
                     4. (delaybeforechecks=120s) wait for DNS to propagate
                     5. LE queries the TXT record and validates
                     6. lego deletes the TXT record
                     7. LE issues the wildcard cert, cached in acme.json
            then ─► serve the same cert for every *.example.com hostname
```

One cert per base domain covers every subdomain - much friendlier with rate limits, no per-host ACME calls, and works even when `:80` is unreachable.

### Cert provisioning gotcha - `tls.domains` is required for `HostRegexp`

Traefik's per-SNI cert auto-fetch only triggers for explicit `Host(...)` rules. The apache catch-all uses `HostRegexp(...)`, which is too generic for Traefik to know what to fetch certs for. **The router needs an explicit `tls.domains` block** listing each cert + SANs, or it'll just serve the default self-signed cert for everything.

`deploy.py` handles this automatically - every entry in `apache.domains` (config) or the comma-separated interview answer becomes a `tls.domains` entry with the right SANs for the chosen `tls_mode`.

### Verifying real LE certs

```bash
# What cert is being served right now?
curl -kvI https://example.com/ 2>&1 | grep -iE 'subject|issuer|notAfter'
# real LE prod:  issuer=CN=R3 ... O=Let's Encrypt
# self-signed:   issuer=CN=TRAEFIK DEFAULT CERT
# LE staging:    issuer=CN=(STAGING) Pretend Pear X1

# Or with openssl (uses its own CA store, not Windows / SChannel):
echo | openssl s_client -connect example.com:443 -servername example.com 2>/dev/null \
  | openssl x509 -noout -subject -issuer -dates

# What certs has Traefik actually obtained?
ssh user@host '
  TID=$(docker compose -f ~/site-edge/docker-compose.yml ps -q traefik)
  docker exec "$TID" cat /letsencrypt/acme.json | python3 -c "
import json,sys; d=json.load(sys.stdin)
for c in d.get(\"le\",{}).get(\"Certificates\") or []:
    print(c[\"domain\"][\"main\"], \"+\", c[\"domain\"].get(\"sans\") or [])"
'
```

### Renewal and expiry monitoring

Traefik renews each cert once it is within 30 days of expiry, checking at startup and every 24 hours. When a renewal fails, Traefik logs `Error renewing ACME certificate` and keeps serving the old cert, even after it expires. Let's Encrypt [sends no expiry emails](https://letsencrypt.org/docs/expiration-emails/), so watch the dates yourself, with an uptime monitor that checks cert expiry or with this check on a schedule:

```bash
for h in example.com dev1.example.com prod1.example.com; do
  if echo | openssl s_client -connect "$h:443" -servername "$h" 2>/dev/null \
    | openssl x509 -noout -checkend $((21 * 86400)) >/dev/null 2>&1; then
    echo "ok    $h"
  else
    echo "FAIL  $h expires within 21 days, or serves no cert"
  fi
done
```

To retry a failed renewal, find the cause with [Debugging cert issues on the server](#debugging-cert-issues-on-the-server), fix it, then recreate the container. Save the log first, because recreating the container discards it:

```bash
ssh user@edge-host
cd ~/site-edge
docker compose logs traefik > "traefik-$(date +%F).log" 2>&1
docker compose up -d --force-recreate traefik
```

The stored certs survive, and Traefik renews only those that are due. Use `--force-recreate` rather than `docker compose restart`, which does not reload `.env`.

### Switching to DNS-01 wildcard

1. **Pick a supported DNS provider.** Lego's full list: <https://go-acme.github.io/lego/dns/>. Common ones: `cloudflare`, `route53`, `digitalocean`, `desec`, `hetzner`, `namecheap`, `googlecloud`, `vultr`, `gandiv5`, `ovh`, `zoneedit`, `dynadot`. Each reads its credentials from specific env vars.

2. **Get an API token from the provider.** It needs Edit / Update permissions on the DNS zone for your domain. Examples:

   | Provider       | Required env vars                                                                | Token URL                                                |
   | -------------- | -------------------------------------------------------------------------------- | -------------------------------------------------------- |
   | Cloudflare     | `CLOUDFLARE_DNS_API_TOKEN` (zone-scoped, "Edit DNS" permission)                  | <https://dash.cloudflare.com/profile/api-tokens>         |
   | Route 53 (AWS) | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`, `AWS_HOSTED_ZONE_ID` | IAM → Users → Access keys                                |
   | DigitalOcean   | `DO_AUTH_TOKEN`                                                                  | <https://cloud.digitalocean.com/account/api/tokens>      |
   | deSEC          | `DESEC_TOKEN`                                                                    | <https://desec.io/tokens>                                |
   | Hetzner DNS    | `HETZNER_API_KEY`                                                                | <https://dns.hetzner.com/settings/api-token>             |
   | Namecheap      | `NAMECHEAP_API_USER`, `NAMECHEAP_API_KEY` (+ caller IP whitelisting)             | <https://ap.www.namecheap.com/settings/tools/apiaccess/> |
   | ZoneEdit       | `ZONEEDIT_USER`, `ZONEEDIT_AUTH_TOKEN`                                           | ZoneEdit dashboard → DNS Settings → "Dynamic DNS" tab    |
   | Dynadot        | `DYNADOT_API_KEY`, `DYNADOT_API_SECRET`                                          | Dynadot → Tools → API                                    |

   **Minimum Traefik version** depends on the provider, because Traefik bundles lego at build time. ZoneEdit was added in lego v4.25 (Traefik v3.5.1 and newer). Dynadot was added in lego v5.1 (Traefik 3.7.10 and newer, which ship lego v5). Older images fail at startup with `unrecognized DNS provider: <name>`. [`docker-compose.yml`](docker-compose.yml) pins `traefik:v3.8.3` (lego v5.10.3); Traefik 3.6 and older get no security fixes. A version bump keeps `acme.json`, but read Traefik's [migration notes](https://doc.traefik.io/traefik/migrate/v3/) first.

3. **Set `tls_mode: dns-01-wildcard`** plus `dns_provider:` in your config (or answer them at the interview). Re-run `deploy.py` - it'll render the right `dnschallenge` flags into `docker-compose.yml` and the `*.<domain>` SANs into `routes.yml`.

4. **Add the provider env vars to `.env`.** Two equally good options:

   **(a) Local file at `edge/.env` (recommended).** `deploy.py` auto-merges `edge/.env` into the rendered `.env` it pushes to the remote, so secrets you put there ride along with every deploy:

   ```bash
   cat >> edge/.env <<'EOF'
   CLOUDFLARE_DNS_API_TOKEN=your_token_here
   EOF
   chmod 600 edge/.env
   ./edge/deploy.py user@edge-host    # auto-detects config.yaml, merges local .env
   ```

   `edge/.env` is gitignored, so secrets stay on your machine. Anything you define there overrides the rendered `ACME_EMAIL` / `TRAEFIK_DASHBOARD_AUTH=` defaults; everything else (DNS provider tokens, anything custom) is appended to the remote `.env`. Works with `--reuse` too - that mode skips the interview but still pushes `edge/.env` verbatim so you can rotate secrets without redoing routing.

   **(b) Edit on the remote directly.** If you'd rather keep secrets only on the server:

   ```bash
   ssh user@edge-host
   cd ~/site-edge
   cat >> .env <<'EOF'
   CLOUDFLARE_DNS_API_TOKEN=your_token_here
   EOF
   chmod 600 .env
   docker compose up -d --force-recreate traefik
   ```

   `docker-compose.yml`'s `env_file: .env` directive passes every variable in `.env` through to the traefik container, where lego picks up the provider creds automatically.

5. **Turn off CNAME following if the zone has a wildcard CNAME.** Lego follows a CNAME on `_acme-challenge.<domain>` and writes the TXT record at its target. A wildcard record such as `*.example.com CNAME example.com` also matches `_acme-challenge.example.com`, so lego writes to `example.com` and the challenge can fail. Check the zone:

   ```bash
   dig +short CNAME _acme-challenge.example.com
   ```

   If this prints a name, add the flag to the same `.env` as the provider credentials:

   ```bash
   LEGO_DISABLE_CNAME_SUPPORT=true
   ```

   A wildcard A record needs no flag. The flag applies to every DNS-01 domain in the deploy, so leave it out if you delegate `_acme-challenge` to another zone by CNAME on purpose.

6. **Verify** with the `curl -kvI` command above. The first request after switching modes triggers an ACME challenge (DNS provisioning takes ~60–120s for DNS to propagate); subsequent requests use the cached wildcard cert instantly.

### Provider walkthrough: Dynadot

lego's `dynadot` provider (lego v5.1+, so Traefik 3.7.10+) adds the `_acme-challenge` TXT record through Dynadot's REST API and deletes it after validation.

1. **Get a key.** Dynadot → Tools → API (unlock the account from that page first). The production key is `DYNADOT_API_KEY`; the secret key, which signs REST API requests, is `DYNADOT_API_SECRET`. If Dynadot lets you create a second key with permissions limited to DNS commands, use that one here: an account key can change nameservers and registrations of every domain in the account. An IP allowlist only helps if the edge host's public address is stable.

2. **Set the domain's provider** in `edge/config.yaml`:

   ```yaml
   apache:
     domains:
       - main: example.com
         tls_mode: dns-01-wildcard
         dns_provider: dynadot
         sans: [www.example.com]
   ```

3. **Add the env vars to `edge/.env`:**

   ```bash
   cat >> edge/.env <<'EOF'
   DYNADOT_API_KEY=your_key
   DYNADOT_API_SECRET=your_secret
   DYNADOT_TTL=300
   DYNADOT_PROPAGATION_TIMEOUT=600
   DYNADOT_POLLING_INTERVAL=10
   EOF
   chmod 600 edge/.env
   ```

   Dynadot DNS has one TTL per zone, so set `DYNADOT_TTL` to the zone's TTL (lego's default is 120) and a renewal leaves the zone's TTL alone. lego's default propagation timeout is 60 seconds; 600 leaves room for a slow update. The polling interval is how often lego asks the zone's nameservers whether the record is there yet (DNS queries, not API calls); 10 seconds instead of the default 2 is plenty within a 10-minute window.

4. **Whole-zone tools must wait.** A tool that rewrites the whole zone (Dynadot's `set_dns2`, or a DNS manager built on it) deletes the challenge if it runs during a renewal. Make such a tool refuse to write a zone that holds an `_acme-challenge` TXT record, and show one as a note rather than as drift. Dynadot's command API does not list records added through its REST API, which lego uses, so ask the zone's nameservers for `_acme-challenge` as well.

5. **Test with Let's Encrypt staging before deploying.** Changing a domain's provider gives it a new resolver (`le-dns-dynadot`) and a new store (`acme-le-dns-dynadot.json`), so Traefik asks production Let's Encrypt for a certificate right after the deploy. Prove the key and the API first with a standalone lego on the edge host, with the two key variables in a mode-600 env file:

   ```bash
   docker run --rm --env-file ~/lego-test.env -v ~/lego-test:/data goacme/lego:v5.10.3 \
     run --server letsencrypt-staging --email you@example.com --accept-tos --dns dynadot --path /data \
     -d example.com -d '*.example.com'
   ```

### Provider walkthrough: Namecheap

Namecheap's API is gated behind eligibility + IP whitelisting, which makes it the most setup-heavy of the common providers. If you can't satisfy the eligibility check below, fall back to HTTP-01 for the Namecheap-hosted domain (per-domain `tls_mode: http-01` override in `apache.domains[]` - the rest can still use a wildcard provider).

1. **Confirm your account is API-eligible.** Namecheap requires one of:
   * 20+ domains in your account, or
   * $50+ in account balance, or
   * $50+ spent in the last 2 years.

   No path through the API works without this.

2. **Enable API access.** Log into Namecheap → profile menu → **Tools** → **Namecheap API Access** (direct link: <https://ap.www.namecheap.com/settings/tools/apiaccess/>). Toggle **API Access** ON and accept the terms.

3. **Copy your API key.** Same page, **API Key** field. This is `NAMECHEAP_API_KEY`. Your Namecheap username is `NAMECHEAP_API_USER`.

4. **Whitelist your edge host's public IP.** Same page, **Whitelisted IPs** section → **Edit** → add the public IP your edge host presents to the internet (the same IP your DNS A records resolve to). Namecheap rejects API calls from any other IP with `Invalid request IP`. If your edge host's public IP is dynamic, you'll need to update this list every time it changes (or use a script that calls Namecheap's "Set IP" API endpoint).

5. **Set deploy.py config.** In `edge/config.yaml`:

   ```yaml
   acme:
     tls_mode: dns-01-wildcard
     dns_provider: namecheap
   ```

   Or per-domain (when only some domains are at Namecheap):

   ```yaml
   apache:
     domains:
       - main: example.com
         tls_mode: dns-01-wildcard
         dns_provider: namecheap
         sans: [www.example.com]
   ```

6. **Set the env vars in `edge/.env` (gets pushed automatically):**

   ```bash
   cat >> edge/.env <<'EOF'
   NAMECHEAP_API_USER=your_namecheap_username
   NAMECHEAP_API_KEY=your_api_key_here
   EOF
   chmod 600 edge/.env
   ./edge/deploy.py user@edge-host
   # Watch the cert come in:
   ssh user@edge-host 'cd ~/site-edge && docker compose logs -f traefik' | grep -i acme
   ```

**Common Namecheap failures.** `Invalid request IP` = whitelist mismatch (check the IP your traefik container is calling out from - usually the host's public IP, not the docker bridge). `API Key is invalid` = either typo or API access never got enabled. `No Privilege` = account doesn't satisfy the eligibility check.

### Provider walkthrough: ZoneEdit

ZoneEdit's DNS-01 uses the same Dynamic DNS auth token that drives their dyndns updates - there's no separate API token UI.

1. **Log into ZoneEdit** at <https://cp.zoneedit.com/>.

2. **Open your domain's settings.** Domain list → click your domain → **DNS Settings** tab.

3. **Find the dynamic DNS auth token.** Look for **Dynamic DNS** → **DYN Authentication Token**. ZoneEdit shows the token here (regenerate if needed). This is `ZONEEDIT_AUTH_TOKEN`. Your ZoneEdit username is `ZONEEDIT_USER`.

   The token is **per-account**, not per-domain - one token covers every zone in your account.

4. **Set deploy.py config.** In `edge/config.yaml`:

   ```yaml
   acme:
     tls_mode: dns-01-wildcard
     dns_provider: zoneedit
   ```

   Or per-domain (mixing with other providers):

   ```yaml
   apache:
     domains:
       - main: example.com
         tls_mode: dns-01-wildcard
         dns_provider: zoneedit
         sans: [www.example.com]
   ```

5. **Set the env vars in `edge/.env` (gets pushed automatically):**

   ```bash
   cat >> edge/.env <<'EOF'
   ZONEEDIT_USER=your_zoneedit_username
   ZONEEDIT_AUTH_TOKEN=your_auth_token
   LEGO_DISABLE_CNAME_SUPPORT=true
   EOF
   chmod 600 edge/.env
   ./edge/deploy.py user@edge-host
   # Watch the cert come in:
   ssh user@edge-host 'cd ~/site-edge && docker compose logs -f traefik' | grep -i acme
   ```

   ZoneEdit accepts only TXT records named `_acme-challenge`, so `LEGO_DISABLE_CNAME_SUPPORT` is required when the zone has a wildcard CNAME. See step 5 of [Switching to DNS-01 wildcard](#switching-to-dns-01-wildcard).

**ZoneEdit gotcha.** Their TXT record propagation is sometimes slow, even for the rendered 120s `delaybeforechecks`. If you see `TXT record not found` failures, raise it as described in [ZoneEdit-specific](#zoneedit-specific).

### Checking your Traefik version

```bash
docker compose exec traefik traefik version
```

Bumping is just an `image:` tag change in [`docker-compose.yml`](docker-compose.yml) - `acme.json` is in a named volume and survives the upgrade unchanged. If a DNS provider isn't recognized at startup (`unrecognized DNS provider: <name>`), the Traefik image is older than the lego release that added it; bump to a newer tag.

### Debugging cert issues on the server

When a domain serves the wrong cert (default self-signed), throws `ERR_CERT_AUTHORITY_INVALID`, or never moves off the staging cert, work through these checks in order. Each one rules out a different layer.

#### 1. What cert is actually being served?

```bash
# From any machine that can reach the edge host's :443
echo | openssl s_client -connect example.com:443 -servername example.com 2>/dev/null \
  | openssl x509 -noout -subject -issuer -dates

# Issuer interpretation:
#   CN=R10 / R11 ... O=Let's Encrypt              -> real LE prod cert (good)
#   CN=(STAGING) Pretend Pear X1 ... O=...        -> LE staging (test cert; not browser-trusted)
#   CN=TRAEFIK DEFAULT CERT                       -> Traefik's self-signed fallback (no LE cert exists)
```

If you see `TRAEFIK DEFAULT CERT`, Traefik never successfully provisioned a cert for that hostname - proceed to step 2. If you see a real LE cert but the browser still complains, your client's CA store is stale (run a working CA-cert update; on Windows MSYS2 use openssl rather than `curl --schannel`).

#### 2. What did Traefik try, and what happened?

```bash
ssh user@edge-host
cd ~/site-edge

# Live tail filtered to ACME activity for one domain:
docker compose logs -f traefik 2>&1 | grep -iE 'acme|example\.com|le-dns|le-http'

# Last 200 ACME-relevant lines (good for "what happened earlier today"):
docker compose logs --tail=200 traefik 2>&1 | grep -iE 'acme|certificate|challenge|le-' | less
```

Common log patterns and what they mean:

| Log fragment                                             | Diagnosis                                                                |
| -------------------------------------------------------- | ------------------------------------------------------------------------ |
| `Unable to obtain ACME certificate for domains`          | Challenge failed - real reason is on a nearby line. Don't stop here.     |
| `Cannot retrieve the ACME challenge`                     | One of: bot scanner (ignore - see "Bot-noise"), DNS misconfig, token bad |
| `acme: error: 403 ... unauthorized`                      | LE got no token from the IP in the error. Not your IP? Fix the A record. |
| `704: Only _acme-challenge TXT records may be updated`   | ZoneEdit zone has a wildcard CNAME. Set `LEGO_DISABLE_CNAME_SUPPORT`.    |
| `lookup acme-v02.api.letsencrypt.org ... misbehaving`    | The edge host's own DNS is failing, so no cert can renew. Fix it first.  |
| `time-out during recursive query / DNS lookup timed out` | TXT record propagation too slow. Raise `delaybeforechecks`.              |
| `account does not exist`                                 | acme.json is corrupt or partial. Stop, back up, then delete that file.   |
| `urn:ietf:params:acme:error:rateLimited`                 | LE production rate limit hit. Switch to staging until you fix it.        |

#### 3. What does the resolver's acme.json actually contain?

Each cert resolver stores its issued certs in `/letsencrypt/acme-<name>.json` inside the traefik container. With multi-resolver setups, inspect each separately to see which one provisioned what:

```bash
TID=$(docker compose ps -q traefik)

# List all acme stores (one per resolver):
docker exec "$TID" ls -la /letsencrypt/

# Pretty-print every resolver's certs (python3 runs on the host; the traefik image has none):
for f in $(docker exec "$TID" sh -c 'ls /letsencrypt/acme-*.json'); do
  echo "=== $f ==="
  docker exec "$TID" cat "$f" | python3 -c '
import json, sys
for resolver, body in json.loads(sys.stdin.read() or "{}").items():
    print("  resolver:", resolver)
    print("    account:", (body.get("Account") or {}).get("Email"))
    for c in body.get("Certificates") or []:
        print("    cert:", c["domain"]["main"], "sans =", c["domain"].get("sans") or [])
'
done

# Spot-check one resolver:
docker exec "$TID" cat /letsencrypt/acme-le-dns-namecheap.json | head -40
```

A resolver's file with `"Certificates": null` (or missing the cert you expected) means provisioning never succeeded - the log from step 2 has the reason.

#### 4. Did the DNS-01 challenge actually publish the TXT record?

When a DNS-01 challenge fails ambiguously, watch the TXT record from outside the host. The record exists only during the challenge, for a few minutes with the rendered 120s `delaybeforechecks`:

```bash
# From your laptop (NOT the edge host, since you want to test public DNS):
# Run during the challenge - re-trigger by restarting traefik or deleting that resolver's acme-<name>.json
while true; do
  dig +short TXT _acme-challenge.example.com @1.1.1.1
  date
  sleep 5
done

# Empty results during the whole challenge window = lego never wrote the record
#   -> provider API call is failing silently, check creds + permissions in the logs
# A hostname instead of a quoted token = a CNAME covers _acme-challenge
#   -> set LEGO_DISABLE_CNAME_SUPPORT=true (step 5 of "Switching to DNS-01 wildcard")
# Records appear briefly, then LE still fails
#   -> raise delaybeforechecks (slow secondaries), or LE was rate-limited
# Record stays past challenge end (a minute or two)
#   -> harmless; lego cleans up but doesn't block on it
```

#### 5. Force a single resolver to re-provision

To make Traefik try again from scratch (without nuking everything):

```bash
ssh user@edge-host
cd ~/site-edge

# Pick ONE resolver to retry; leave the others' caches alone:
docker compose stop traefik
docker run --rm -v site-edge_traefik-letsencrypt:/data alpine \
  rm -f /data/acme-le-dns-namecheap.json
docker compose up -d traefik
docker compose logs -f traefik 2>&1 | grep -iE 'acme|le-dns-namecheap'
```

Don't do this casually with the production LE caServer - it counts toward the 50-certs-per-week-per-domain rate limit. If you're iterating, switch to staging first (see "Backup / restore the cert store" below for the staging caServer flag).

#### Namecheap-specific

* **`Invalid request IP`** - your edge host's outbound public IP isn't whitelisted at <https://ap.www.namecheap.com/settings/tools/apiaccess/>. Find what IP traefik is calling out from:

  ```bash
  ssh user@edge-host 'docker compose -f ~/site-edge/docker-compose.yml exec traefik wget -qO- https://api.ipify.org'
  # Add that IP to the Namecheap whitelist. If it differs from your DNS A-record IP, your host has split inbound/outbound IPs - whitelist the OUTBOUND one (what shows up here).
  ```

* **`API Key is invalid` / `No Privilege`** - re-check API access toggle is ON and the eligibility gate (20+ domains, $50 balance, or $50 in 2yr spend). The toggle silently flips OFF if eligibility lapses.

* **Slow propagation only on Namecheap** - their public secondaries are slower than `1.1.1.1`. Raise `delaybeforechecks` above the rendered 120s for that resolver, or switch the per-domain override to a faster provider (Cloudflare's TXT publishing is near-instant).

* **Validate the API works at all** - without leaving deploy.py, hit the namecheap.domains.getList endpoint by hand and look for `<ApiResponse Status="OK">`:

  ```bash
  curl -sS "https://api.namecheap.com/xml.response?ApiUser=USER&ApiKey=KEY&UserName=USER&Command=namecheap.domains.getList&ClientIp=YOUR_PUBLIC_IP" | head -20
  ```

#### ZoneEdit-specific

* **`401 Unauthorized` / `403 Forbidden`** in the lego output - token is wrong or expired. Regenerate it in the dashboard (DNS Settings → Dynamic DNS → DYN Authentication Token). The token is per-account; one fresh token unblocks every zone in your account.

* **`704: Only _acme-challenge TXT records may be updated (example.com)`** - the zone has a wildcard CNAME, so lego tried to write the challenge at `example.com`. The credentials are fine. On the edge host:

  ```bash
  cd ~/site-edge
  printf '\nLEGO_DISABLE_CNAME_SUPPORT=true\n' >> .env
  docker compose up -d --force-recreate traefik
  ```

  Add the same line to the local `edge/.env`, because the next deploy overwrites the remote file.

* **TXT record never appears (`dig` returns empty during challenge)** - ZoneEdit DNS API has a multi-minute publishing delay on shared infra. Symptoms: lego logs `Cannot find TXT record` after the 120s `delaybeforechecks` window. Two fixes:

  1. **Raise `delaybeforechecks` to 300s** - edit the rendered `docker-compose.yml` on the edge host, and repeat the edit after each deploy, which renders the file again:

     ```bash
     cd ~/site-edge
     sed -i '/le-dns-zoneedit/s/delaybeforechecks=120s/delaybeforechecks=300s/' docker-compose.yml
     docker compose up -d --force-recreate traefik
     ```

  2. **Verify the zone is actually administered by your account** - if a domain was transferred mid-flight or the zone is delegated to a sub-account, the auth token won't have write access despite the API call returning success. The dashboard's zone list is authoritative.

* **Wrong zone matched** - ZoneEdit's lego provider walks up the FQDN looking for the closest registered zone. If you have both `example.com` and `sub.example.com` as separate zones, the TXT goes into whichever zone's apex matches first. Check ZoneEdit's zone list and consolidate or split as needed.

#### `unrecognized DNS provider: <name>` at startup

Lego (Traefik's ACME library) only knows the providers in <https://go-acme.github.io/lego/dns/>. Any other value of `dns_provider:` produces this error and the resolver fails to start. Common gotchas: `zoneedit` needs Traefik v3.5.1 or newer, and `dynadot` needs Traefik 3.7.10 or newer - see step 2 of [Switching to DNS-01 wildcard](#switching-to-dns-01-wildcard).

#### Stale `acme.json` from a pre-multi-resolver deploy

If you upgraded to multi-resolver from an older deploy, you may see a `providerName=le.acme` line in the logs alongside the new `le-http.acme` / `le-dns-*.acme` lines. That's a leftover `/letsencrypt/acme.json` (the pre-rename single-resolver store). Harmless - no router references it - but you can clean up:

```bash
ssh user@edge-host
docker exec $(docker compose -f ~/site-edge/docker-compose.yml ps -q traefik) \
  rm -f /letsencrypt/acme.json
docker compose -f ~/site-edge/docker-compose.yml up -d --force-recreate traefik
```

### Bot-noise expectation-setting

Traefik's logs will contain entries like:

```text
ERR Cannot retrieve the ACME challenge for somerandom.com (token "index.php")
ERR Cannot retrieve the ACME challenge for puppet-ca/v1/... (token "...")
```

These are **scanner traffic**, not your ACME flow. Bots probe for poorly-configured ACME endpoints with malformed tokens. Harmless noise - they don't burn your Let's Encrypt rate limit (failures are counted per *registered* domain, and these aren't yours). Filter them out of "real" ACME activity by grepping `example.com` (or your domain) specifically.

### Backup / restore the cert store

The `acme.json` file holds your registered ACME account, all issued certs, and their private keys. Lives in the named volume Docker prefixes with the compose project name:

```bash
ssh user@edge-host
docker volume ls --format '{{.Name}}' | grep traefik-letsencrypt
# usually: site-edge_traefik-letsencrypt

# Backup:
docker run --rm -v site-edge_traefik-letsencrypt:/data alpine \
  tar czf - /data > acme-$(date +%F).tgz

# Restore on a new host (after `docker compose up -d` once):
docker compose down
docker run --rm -i -v site-edge_traefik-letsencrypt:/data alpine \
  tar xzf - -C / < acme-2026-04-26.tgz
docker compose up -d
```

If you wipe `acme.json` (clean retry) all certs are re-provisioned on next access. With production Let's Encrypt this counts toward the rate limit (50 certs / registered domain / week), so don't do it casually - switch to LE staging first if you're iterating:

```yaml
# docker-compose.yml command flags, additional line:
- "--certificatesresolvers.le.acme.caServer=https://acme-staging-v02.api.letsencrypt.org/directory"
```

Staging certs aren't trusted by browsers but you can iterate as much as you want without burning rate limits.

### `--config` schema reference

[`config.EXAMPLE.yaml`](config.EXAMPLE.yaml) documents every field with comments. Brief overview:

```yaml
acme:
  email: you@example.com
  tls_mode: http-01            # or dns-01-wildcard
  dns_provider: cloudflare     # required iff tls_mode == dns-01-wildcard

dev1:
  host: dev1.example.com
  url: http://192.168.1.50:8080

prod1:
  host: prod1.example.com
  url: http://192.168.1.51:8080

apache:
  url: http://127.0.0.1:880
  default_domain: example.com  # rewrite-Host fallback for hosts w/o DNS; "" to disable
  domains:
    - example.com              # shorthand: cert covers main + www. SAN
    - main: otherdomain.com    # full form: explicit per-domain SANs
      sans:
        - www.otherdomain.com
        - mail.otherdomain.com
    - main: cloudflare-hosted.com    # per-domain TLS override (optional)
      tls_mode: dns-01-wildcard
      dns_provider: cloudflare       # required when this entry uses dns-01-wildcard
      sans:
        - www.cloudflare-hosted.com
```

Run with the config (or just drop it next to deploy.py and it'll auto-load):

```bash
./edge/deploy.py user@edge-host --config edge/config.yaml
```

### Mixing TLS modes / DNS providers per domain

Each `apache.domains[]` entry can override `tls_mode` and `dns_provider` independently of the global `acme.tls_mode` / `acme.dns_provider`. Useful when domains live with different DNS hosts (one on Cloudflare, another on Namecheap) or when a domain's registrar has no DNS API and you have to fall back to HTTP-01 just for that one.

deploy.py:

* emits one Traefik cert resolver per distinct `(tls_mode, dns_provider)` combo (e.g. `le-http`, `le-dns-cloudflare`, `le-dns-namecheap`)
* splits the apache catch-all router into one router per resolver group, each with its own narrowed `HostRegexp` matching only that group's domains
* names the resolvers' on-disk acme stores `acme-<resolver>.json` so per-provider caches don't collide

Add each provider's API env vars to `edge/.env` on the remote (Cloudflare's `CLOUDFLARE_DNS_API_TOKEN` and Namecheap's `NAMECHEAP_API_KEY` peacefully coexist - lego only uses each provider's vars when the matching resolver runs).

Any field absent from the config still falls back to the interactive prompt. With `--config` the y/N "Push to ..." confirmation is skipped (good for CI / scripted re-deploys); the rendered files are still printed for the log.

Format auto-detected from the file extension: `.toml` (stdlib `tomllib`, Python 3.11+, no extra deps), `.json` (stdlib), `.yaml` / `.yml` (requires `pip install pyyaml`).
