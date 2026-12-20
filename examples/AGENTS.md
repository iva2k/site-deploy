# Working in a website repo

<!-- One shared file for every website repo that deploys with iva2k/site-deploy. The master copy is
     examples/AGENTS.md in site-deploy: edit it there, then copy it unchanged into each site repo, next to a
     CLAUDE.md that holds just "@AGENTS.md". Facts about one site go in that site's README.md, not here. -->

This repo is (or contains) a static website. FS1, the Ubuntu home server behind `iva2k.com`, serves it: Traefik
terminates TLS and proxies to Apache on `127.0.0.1:8080`. The site's own values (domains, deploy user, what is
deployed, anything unusual) are in the **README.md next to this file**; open work is in `TODO.md` if there is one.
Read both before changing anything.

Not every site on FS1 uses this setup. `blondie.bot` (repo `iva2k/blondie`) is not static and keeps its own, more
elaborate deploy: don't apply this file there, and don't move it onto site-deploy.

## Rules

- **A push to `main` publishes.** The deploy workflow uploads the site on every push to `main`.
  Commit and push only when the user asks, and say that the push goes live.
- Treat the repo as public. Never commit passwords, keys, tokens, IP addresses of private machines or raw logs. If
  you find one, tell the user at once.
- Content and server config are separate on purpose (see below). Never make a deploy carry config, and never install
  config yourself: give the user the command.
- Changes outside this repo (DNS, Traefik, the server) follow the rules of the repo that owns them, listed under
  [Shared repos](#shared-repos). Read its AGENTS.md or README first.
- Start with read-only checks on FS1. Show the findings and the exact change, then wait for approval before changing a
  live file, service, DNS record or route.
- Use LF line endings. Files are copied to Linux as they are.

### Commit Messages

A commit message is one imperative line that opens with the reference of every
task whose work it carries: `[#NNN] Brief summary`, or `[#NNN] [#MMM] Brief summary`
for several tasks. The reference leads the line; a summary that ends in its task
reference breaks this rule. Task ids the commit itself adds to the backlog
are exempt: a commit that files new tasks cites their ids anywhere in its line or
not at all. A commit that carries no existing task's work, such as a review or a
fix that belongs to no task, opens with its summary.

* `[#2342] Guard Playwright navigation against transient socket exhaustion`
* `[#2253] [#2259] Complete live fix/store and recheck reporting`
* `File the backlog review-state sprint [#2302]-[#2313]` - new tasks

The chat block carries this one line. An agent that commits directly adds the
trailers its own harness requires below it, but default mode is no trailer.

## Layout

- **Site root:** the repo root, or the folder given as `source:` in the deploy workflow (for example `web/`). This
  file sits in the site root.
- **`html/`** in the site root is the DocumentRoot, the only web-visible folder.
- **`<domain>.conf`** in the site root is the Apache vhost conf for the site and its alias domains.
- **`.github/workflows/deploy*.yml`** (at the repo root) calls `iva2k/site-deploy/.github/workflows/deploy-rsync.yml@v1`.
  Its inputs say what is uploaded: `source`, `exclude`, `vhost_conf`, `stamp_file`.

Default style unless the README says otherwise: plain HTML and CSS, no build step, no cookies, no third-party
requests (fonts and images are served from `html/`), and a `404.html`. Preview locally from the site root:

```bash
python -m http.server 8000 --bind 127.0.0.1 --directory html
```

## How changes reach FS1

**Content** (`html/`, `.htaccess`): push to `main`. The workflow rsyncs the site root to `/var/www/<domain>/` as the
site's deploy user `deploy-<domain-with-dashes>`, which has no sudo and can write only that site. rsync deletes server
files that are gone from the repo, except files matched by `exclude`. `.htaccess` takes effect at once, within what the vhost's
`AllowOverride` permits (`FileInfo Options Indexes Limit` in the example conf).

**Vhost conf:** a deploy uploads it but Apache does not read it, because whoever controls Apache config controls root.
After a push that changes it, the run warns **Vhost conf not applied**. The user installs it on FS1, reviewing the
diff it shows:

```bash
sudo /opt/site-deploy/scripts/site-apply-conf.sh <domain>
```

It runs `apache2ctl configtest` and rolls back if that fails. A conf that uses a new module needs
`sudo a2enmod <module>` first, or configtest fails.

**Other config** (a private console, systemd units, sudoers): some sites keep it in the repo, excluded from the
deploy, with their own installer. The README says how; never move it into the deployed tree.

Check a vhost on FS1 before any DNS or Traefik change, with the Host header and no TLS:

```bash
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' -H 'Host: www.<domain>' http://127.0.0.1:8080/
```

Until Apache has a vhost for a name, its first vhost answers with a **permanent** redirect to another site, which
browsers remember. So the vhost goes live before DNS points at FS1.

## Shared repos

| Repo                                     | Host PC                     | FS1                    | Owns                                                        |
| ---------------------------------------- | --------------------------- | ---------------------- | ----------------------------------------------------------- |
| `iva2k/site-deploy`                      | `D:\dev\site-deploy`        | `/opt/site-deploy`     | deploy workflow, `site-setup.sh`, `site-apply-conf.sh`      |
| `iva2k/admin-linux`                      | `D:\dev\admin-linux`        | `~/admin`              | domain DB, DNS records, ddclient, mail, FS1 services        |
| `iva2k/blondie`, folder `lan-edge/`      | `D:\dev\blondie\lan-edge`   | `~/blondie-edge`       | Traefik: routes and Let's Encrypt certificates              |

### site-deploy

- Server setup, adding a site, key rotation and troubleshooting: `docs/server-setup.md`. Templates for a new site:
  `examples/` (this file, `deploy.yml`, `example.com.conf`).
- Site repos call the workflow at tag `v1`. To change it, test from a branch on one site first, then move the tag; a
  change that breaks callers gets `v2`. Details are in its README.
- `/opt/site-deploy` on FS1 is root-owned and its scripts run as root. Update it only after the user has read the diff:
  `sudo git -C /opt/site-deploy log -p HEAD..origin/main` after a fetch, then `merge --ff-only`.
- Each site's deploy key lives only in that repo's `production` environment secret `SSH_KEY`. Never copy it anywhere
  else, and never handle it yourself: the user pastes it into GitHub.

### admin-linux: domains and DNS

- `domains.yaml` is the domain database: every domain's DNS service, ddclient, web profile, mail and records. A site
  appears as `web: fs1` plus `site: {repo: ...}`; alias domains have `master: <main domain>` and no `site`.
  `DOMAINS.md` is generated from it; never edit it by hand.
- Change DNS only through `domains.yaml`, never on the registrar's site. Then on FS1, from `~/admin/dyndns`:
  `./manage-dyndns.sh dns diff <domain>` (read-only), then `./manage-dyndns.sh dns apply <domain>`, which backs up the
  zone and asks. A domain on parking or other DNS moves with `dns onboard <domain>`.
- Never touch a domain's existing MX, SPF, DKIM or DMARC records while doing web work.
- Regenerating `DOMAINS.md`, ddclient, SSH and `sudo -n` rules: follow admin-linux's AGENTS.md.

### lan-edge: Traefik

- The live config is `lan-edge/config.yaml` on the host PC. It is git-ignored and has no other copy; back it up
  before editing. Sites served by Apache are listed in `apache.domains`, one entry per domain with its `sans`
  (usually `www.<domain>`) and `tls_mode` (`http-01`, or `dns-01-wildcard` where the DNS provider has an API).
- `python lan-edge/deploy.py iva2k.com` rewrites FS1's `~/blondie-edge/dynamic/routes.yml` from that config, keeping
  the old one as `routes.yml.bak-<time>`. **A config missing a domain drops that site's route.** Show the user the
  `apache.domains` change and get approval before running it.
- Extra routes for one site (an ops console, say) are separate files in `~/blondie-edge/dynamic/`, installed by that
  site. A `deploy.py` run leaves them alone.
- Certificate trouble: see the TLS sections of `lan-edge/README.md`.
- lan-edge is part of the blondie repo, so changes to it follow blondie's AGENTS.md.

## Running commands on FS1

Connect with `ssh iva2k.com`. Put several commands in one connection
(`ssh -T -o BatchMode=yes iva2k.com 'bash -s' <<'EOF' ... EOF`): FS1's firewall blocks an address for 10 minutes
after 3 new SSH connections in 20 seconds. Use `sudo -n` only as admin-linux's AGENTS.md allows; when it is refused,
or a script asks a question, give the user the command to run with `ssh -t iva2k.com '...'`.

## Adding a site

In this order; each step's details are in the repo that owns it.

1. **Site repo:** site root with `html/`, `<domain>.conf` from `examples/example.com.conf`, the workflow from
   `examples/deploy.yml`, a copy of this file plus `CLAUDE.md`, and a README with the site's values (domains, canonical
   name, deploy user, deploy path, what is excluded, extra Apache modules).
2. **FS1** (user): `sudo a2enmod <modules the conf needs>`, then
   `sudo /opt/site-deploy/scripts/site-setup.sh <domain> --ssh-host iva2k.com`.
3. **GitHub** (user): `production` environment secrets `SSH_HOST`, `SSH_USER`, `SSH_KEY`, `SSH_KNOWN_HOSTS` from the
   script's output; `SSH_PORT` only if not 22.
4. **Deploy and install the vhost:** run the workflow, then `site-apply-conf.sh <domain>` (user). Check every name
   with the `curl -H 'Host: ...'` line above: the canonical name gives 200, every other name 301 to it.
5. **DNS:** in admin-linux's `domains.yaml`, give the domain and each alias `web: fs1`, the `ddns:` that matches
   its DNS service, and either `site` or `master`; apply each and wait until `nslookup www.<domain> 1.1.1.1` returns FS1's address. Let's Encrypt
   limits retries after failures, so don't move on early.
6. **Traefik:** add each domain to `apache.domains` and run `deploy.py`.
7. **Check from outside:** `https://` on every name gives the same codes as step 4. `000` means the certificate isn't
   ready yet: look at the Traefik logs on FS1.
8. **Inventory:** regenerate admin-linux's `DOMAINS.md`.
