# {{site_name}}

The static site for **<https://{{canonical}}>**: plain HTML and CSS, with no build step, JavaScript, cookies or
third-party requests. It is deployed with [iva2k/site-hosting](https://github.com/iva2k/site-hosting): GitHub Actions
upload it to the server, where Apache serves it on `127.0.0.1:880` behind site-hosting's edge (Traefik), which
terminates TLS. Agents: read [AGENTS.md](AGENTS.md) first.

```text
{{#if in_folder}}{{site_root}}/{{/if}}{{#if at_root}}./{{/if}}
├── AGENTS.md            # how to work here (CLAUDE.md points to it)
├── README.md            # this file: the site's values
├── TASKS.md             # open work (format: AGENTS.md, "Backlog")
├── DONE_TASKS.md        # archived sprints
├── CHANGELOG.md         # one line per archived task
├── {{domain}}.conf  # Apache vhosts: redirects, security headers, caching
└── html/                # the DocumentRoot: what visitors get
    ├── index.html
    ├── 404.html
    ├── site.css
    ├── robots.txt
    └── assets/
```

## The site's values

| What | Value |
| --- | --- |
| Canonical name | `{{canonical}}`; every other name redirects to it with a 301 |
| Domains | `{{domain}}`{{#if aliases}}, and {{aliases}} redirecting to it{{/if}} ({{names}}) |
| Site root | {{#if in_folder}}`{{site_root}}/`: only it is uploaded{{/if}}{{#if at_root}}the repo root{{/if}} |
| Deploy path | `/var/www/{{domain}}`, DocumentRoot `/var/www/{{domain}}/html` |
| Deploy user | `{{deploy_user}}`: owns the deploy path, no sudo |
| Secrets | `production` environment: `SSH_HOST`, `SSH_USER`, `SSH_KEY`, `SSH_KNOWN_HOSTS`, and `SSH_PORT` if not 22 |
| Deploy stamp | `/var/www/{{domain}}/DEPLOY.json`, outside the DocumentRoot |
| Apache modules | `headers`, `deflate`, `remoteip` |
| Excluded | nothing beyond the workflow's defaults |

## Editing

```bash
python -m http.server 8000 --bind 127.0.0.1 --directory {{site_path}}html
# open http://localhost:8000/
```

Pushing a change {{#if in_folder}}under `{{site_root}}/` {{/if}}to `main` deploys it: **Deploy** calls site-hosting's
shared workflow, which uploads the site root to `/var/www/{{domain}}/` with rsync and deletes files that are gone from
the repo. Commit no symlinks: the server doesn't follow them.

Once enabled during launch, **Check live site** runs after each successful deploy on `main`. It compares
`https://{{canonical}}/` with `{{site_path}}html/index.html` at the deployed commit. You can also run the check
manually from Actions without uploading anything.

`{{domain}}.conf` is uploaded but not installed: whoever can change Apache's config can run commands as root, and the
deploy key must not be able to. After a push that changes it, the run warns **Vhost conf not applied**, and an admin
installs it on the server after reading the diff it shows:

```bash
sudo /opt/site-hosting/scripts/site-apply-conf.sh {{domain}}
```

## First-time setup

{{#if launch}}
The `[Sprint] Launch` tasks in [TASKS.md](TASKS.md), in order. They follow AGENTS.md, "Adding a site"; the DNS and
edge steps depend on the server, which AGENTS.md's "This server" describes. Set the repository variable `LIVE_CHECK` to `on` after launch.
{{/if}}
{{#if automated}}
The site command handles deployment and the live check. See TASKS.md for content and HSTS.
{{/if}}
