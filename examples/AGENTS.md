# Working in a website repo

<!-- Shared part: everything above the "This server" marker comes from iva2k/site-hosting's examples/AGENTS.md. Keep
     it unchanged in every site repo and edit it there. Everything below the marker belongs to this repo: how the
     server this site runs on is operated, and which private repos this repo may name. Facts about the site itself go
     in the README.md next to this file. A CLAUDE.md next to it holds just "@AGENTS.md". -->

This repo is (or contains) a static website deployed with [iva2k/site-hosting](https://github.com/iva2k/site-hosting):
GitHub Actions upload it to its server, where Apache serves it on `127.0.0.1:8080` behind site-hosting's edge
(Traefik), which terminates TLS. The site's own values (domains, deploy user, what is deployed, anything unusual) are in
the **README.md next to this file**; open work is in `TODO.md` if there is one. How the server is run is in
[This server](#this-server) below. Read all three before changing anything.

## Rules

- **A push to `main` publishes.** The deploy workflow uploads the site on every push to `main`.
  Commit and push only when the user asks, and say that the push goes live.
- **Name only the repos this repo may name.** A public repo names only public repos, in code, docs, comments and
  commit messages. A private repo may also name the private repos that [This server](#this-server) lists, and no
  others. Then any repo can be opened to the public without scrubbing it. Name the server itself only as
  [This server](#this-server) does.
- Treat the repo as public. Never commit passwords, keys, tokens, IP addresses of private machines or raw logs. If
  you find one, tell the user at once.
- Content and server config are separate on purpose (see below). Never make a deploy carry config, and never install
  config yourself: give the user the command.
- Changes outside this repo (DNS, the edge, the server) follow the rules of the repo that owns them, which
  [This server](#this-server) names. Read its AGENTS.md or README first.
- Start with read-only checks on the server. Show the findings and the exact change, then wait for approval before
  changing a live file, service, DNS record or route.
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
- **`.github/workflows/deploy*.yml`** (at the repo root) calls `iva2k/site-hosting/.github/workflows/deploy-rsync.yml@v1`.
  Its inputs say what is uploaded: `source`, `exclude`, `vhost_conf`, `stamp_file`.

Default style unless the README says otherwise: plain HTML and CSS, no build step, no cookies, no third-party
requests (fonts and images are served from `html/`), and a `404.html`. Preview locally from the site root:

```bash
python -m http.server 8000 --bind 127.0.0.1 --directory html
```

## How changes reach the server

**Content** (`html/`, `.htaccess`): push to `main`. The workflow rsyncs the site root to `/var/www/<domain>/` as the
site's deploy user `deploy-<domain-with-dashes>`, which has no sudo and can write only that site. rsync deletes server
files that are gone from the repo, except files matched by `exclude`. `.htaccess` takes effect at once, within what the vhost's
`AllowOverride` permits (`FileInfo Options Indexes Limit` in the example conf).

**Vhost conf:** a deploy uploads it but Apache does not read it, because whoever controls Apache config controls root.
After a push that changes it, the run warns **Vhost conf not applied**. The user installs it on the server, reviewing
the diff it shows:

```bash
sudo /opt/site-hosting/scripts/site-apply-conf.sh <domain>
```

It runs `apache2ctl configtest` and rolls back if that fails. A conf that uses a new module needs
`sudo a2enmod <module>` first, or configtest fails.

**Other config** (a private console, systemd units, sudoers): some sites keep it in the repo, excluded from the
deploy, with their own installer. The README says how; never move it into the deployed tree.

Check a vhost on the server before any DNS or edge change, with the Host header and no TLS:

```bash
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' -H 'Host: www.<domain>' http://127.0.0.1:8080/
```

A name that reaches Apache without a vhost of its own gets Apache's first vhost, which is some other site unless the
server has a parking vhost. So the vhost goes live before DNS points at the server.

## site-hosting: workflow, server scripts, edge

- Server setup, adding a site, key rotation and troubleshooting: `docs/server-setup.md`. Templates for a new site:
  `examples/` (this file, `deploy.yml`, `example.com.conf`). The edge (Traefik, its certificates and `deploy.py`) is
  documented in `edge/README.md`, including certificate trouble.
- Site repos call the workflow at tag `v1`. To change it, test from a branch on one site first, then move the tag; a
  change that breaks callers gets `v2`. Details are in its README.
- `/opt/site-hosting` on the server is root-owned and its scripts run as root. Update it only after the user has read
  the diff: `sudo git -C /opt/site-hosting log -p HEAD..origin/main` after a fetch, then `merge --ff-only`.
- Each site's deploy key lives only in that repo's `production` environment secret `SSH_KEY`. Never copy it anywhere
  else, and never handle it yourself: the user pastes it into GitHub.
- **The edge** routes a domain and gets its certificate only when the server's edge config lists it. A deploy of the
  edge rewrites the server's `routes.yml`, so a domain missing from that config loses its route: render first
  (`edge/deploy.py --render-only`), diff against the server, and deploy only after the user has read the diff.
  Extra routes for one site (an ops console, say) are separate files next to `routes.yml`; a deploy leaves them alone.

## Adding a site

In this order; each step's details are in the repo that owns it.

1. **Site repo:** site root with `html/`, `<domain>.conf` from `examples/example.com.conf`, the workflow from
   `examples/deploy.yml`, this file plus `CLAUDE.md`, and a README with the site's values (domains, canonical name,
   deploy user, deploy path, what is excluded, extra Apache modules).
2. **Server** (user): `sudo a2enmod <modules the conf needs>`, then
   `sudo /opt/site-hosting/scripts/site-setup.sh <domain> --ssh-host <host GitHub connects to>`.
3. **GitHub** (user): `production` environment secrets `SSH_HOST`, `SSH_USER`, `SSH_KEY`, `SSH_KNOWN_HOSTS` from the
   script's output; `SSH_PORT` only if not 22.
4. **Deploy and install the vhost:** run the workflow, then `site-apply-conf.sh <domain>` (user). Check every name
   with the `curl -H 'Host: ...'` line above: the canonical name gives 200, every other name 301 to it.
5. **DNS and the edge:** as [This server](#this-server) says. Wait until public DNS (`nslookup www.<domain> 1.1.1.1`)
   returns the server's address before the edge requests a certificate: Let's Encrypt limits retries after failures.
6. **Check from outside:** `https://` on every name gives the same codes as step 4. `000` means the certificate isn't
   ready yet: look at the edge's Traefik log.

<!-- ===== This server: below this line, this repo's own part; above it, site-hosting's examples/AGENTS.md. ===== -->

## This server

Describe here the server this site runs on: how to reach it and its limits, the repo that owns its operation (DNS,
the edge's config, server rules) and the steps it adds to [Adding a site](#adding-a-site), and the private repos this
repo may name. Until then: none.
