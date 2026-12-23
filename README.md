# site-hosting

Shared hosting for static sites that Apache serves from one server behind Traefik. Sites are published from GitHub Actions with rsync over SSH; Traefik terminates TLS and routes each domain to Apache. Each site repo keeps its own content and vhost conf. This repo holds the workflow they call, the server scripts they share, and the edge stack in front of them. Nothing server-specific lives here: the server's own edge config and secrets stay with whoever runs it.

## What's here

| Path | What it is |
| --- | --- |
| [`.github/workflows/deploy-rsync.yml`](.github/workflows/deploy-rsync.yml) | Reusable workflow that site repos call to deploy |
| [`scripts/site-setup.sh`](scripts/site-setup.sh) | Server: creates or repairs a site's deploy user, directory and SSH key |
| [`scripts/site-deploy-gate.sh`](scripts/site-deploy-gate.sh) | Server: each deploy key's forced command, which lets through only the workflow's upload into the site's directory and its vhost check |
| [`scripts/site-apply-conf.sh`](scripts/site-apply-conf.sh) | Server: installs a site's vhost conf after you've reviewed it |
| [`examples/starter/`](examples/starter/README.md) | `new-site.py` and its template: a new site repo with its page, vhost conf, deploy workflow, AGENTS.md and a backlog of the launch steps |
| [`examples/AGENTS.md`](examples/AGENTS.md) | Instructions for coding agents in site repos: the shared part above its "This server" marker, which each site repo keeps unchanged and completes with its own server section |
| [`docs/server-setup.md`](docs/server-setup.md) | Server prerequisites, adding a site or a second tree, key rotation, what a deploy key can do, troubleshooting |
| [`edge/`](edge/README.md) | The edge: Traefik with Let's Encrypt (HTTP-01 and DNS-01), routes to Apache and LAN hosts, and `deploy.py`, which sets up the server over SSH (key login, packages, Apache's port, `/opt/site-hosting`) and then renders and pushes the edge from an instance config (`--config`, `--env-file`) |

## How it fits together

- **One deploy user per site.** Each site has its own user, such as `deploy-example-com`. It has no sudo and isn't in the `www-data` group. The site's directory `/var/www/example.com` belongs to that user with group `www-data` and mode `2750`. Apache reads it through the group, and other sites' deploy users can't read it at all. A leaked key from one site's repo can change only that site.
- **A deploy is an rsync.** The site repo is copied into its directory. Nothing runs as root.
- **A deploy key can only upload.** Its forced command, `site-deploy-gate.sh`, lets through an rsync upload into the site's directory, through rsync's restricted wrapper `rrsync`, and the workflow's vhost check. It refuses and logs anything else, such as a shell.
- **Vhost confs are reviewed, not deployed.** Anyone who can edit a vhost conf can run commands as root (through piped logs, for example). So Apache doesn't read confs from the deployed tree. An admin reviews each change and installs a root-owned copy with `site-apply-conf.sh`. Until then, every deploy shows a warning that the conf isn't applied. Content and `.htaccess` changes take effect immediately.
- **Nothing server-specific lives here.** Host names, users, keys and paths all come from the calling repo.

## Use it from a site repo

Start a new site with [`examples/starter/new-site.py`](examples/starter/README.md). Its workflow, `.github/workflows/deploy.yml` in the site repo, calls this one:

```yaml
jobs:
  deploy:
    uses: iva2k/site-hosting/.github/workflows/deploy-rsync.yml@v1
    with:
      deploy_path: /var/www/example.com
      vhost_conf: example.com.conf
    secrets:
      SSH_HOST: ${{ secrets.SSH_HOST }}
      SSH_USER: ${{ secrets.SSH_USER }}
      SSH_KEY: ${{ secrets.SSH_KEY }}
      SSH_PORT: ${{ secrets.SSH_PORT }}
      SSH_KNOWN_HOSTS: ${{ secrets.SSH_KNOWN_HOSTS }}
```

The secrets live in the site repo's `production` environment. GitHub still requires the caller to name each one under `secrets:`; any secret left out reaches the workflow as an empty string.

### Inputs

| Input | Default | Meaning |
| --- | --- | --- |
| `deploy_path` | required | Absolute directory on the server, such as `/var/www/example.com` |
| `source` | `.` | Directory of the repo whose contents are uploaded. If it's a subdirectory, the runner checks out only it (plus files at the repo root), so a repo can keep private files next to its site. |
| `exclude` | none | Extra rsync exclude patterns, one per line. `.git`, `.github`, `.DS_Store` and `Thumbs.db` are always excluded. |
| `vhost_conf` | none | The site's conf, relative to `source`. After the upload the job warns if it differs from the installed copy. |
| `stamp_file` | none | Writes a JSON stamp (`sha`, `ref`, `time`, `run_url`, `repository`) at this path, relative to `source`, and uploads it with the site. Keep it outside the DocumentRoot. |
| `environment` | `production` | GitHub environment holding the secrets |

### Secrets

| Secret | Value |
| --- | --- |
| `SSH_HOST` | Server host name or IP |
| `SSH_USER` | The site's deploy user |
| `SSH_KEY` | That user's private key |
| `SSH_KNOWN_HOSTS` | The server's host keys, as printed by `site-setup.sh`. If it's missing, the job trusts whatever key the server presents, warns about it, and opens several more connections to ask for the keys. |
| `SSH_PORT` | Optional, if not 22 |

### Variables

| Variable | Value |
| --- | --- |
| `DEPLOY_SSH_DEBUG` | Optional, in the site repo or its environment. `1` adds the **Debug SSH** step: host key fingerprints, expected and live, and a verbose log of the connection. Rerunning a job with debug logging does the same. The log can show the server's address, so unset it when you're done. |

### The SSH connection

The job opens one SSH connection and every step reuses it. It tries up to 3 times, 15 seconds each and 10 seconds apart, so a dropped connection doesn't fail the deploy; a refused key or a wrong host key stops it at once. If it still can't connect, see [Connection timed out](docs/server-setup.md#connection-timed-out).

## Versioning

Site repos call `@v1`, a tag that moves forward through compatible changes. To change the workflow:

1. Push the change to a branch, point one site's caller at it (`@my-branch`), and deploy that site.
2. Merge, then move the tag:

   ```bash
   git tag -f v1 && git push -f origin v1
   ```

3. A change that breaks callers, such as a renamed or removed input, gets `v2`. Each site moves when you update its caller.

Changes to `scripts/` reach the server when `/opt/site-hosting` is updated there: `edge/deploy.py` does it after showing you the incoming diff, or you do it by hand (see [server setup](docs/server-setup.md)). Changes to `edge/` reach it with the next `edge/deploy.py` run; `--render-only` writes the files it would push, to compare with the server's first.
