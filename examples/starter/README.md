# Starter: a new static site

`new-site.py` writes a complete site repo for site-hosting: one page and a 404 in plain HTML and CSS, the vhost conf,
the deploy and live check workflows, the shared [AGENTS.md](../AGENTS.md), and a backlog whose first sprint is the launch steps.

```bash
# A site at the root of its own repo, with two domains that redirect to it
python3 examples/starter/new-site.py ../www-example.com --domain example.com \
  --alias example.net --alias example.org --name "Example Co" --description "We make examples."

# A site in web/ of a repo that holds other things too
python3 examples/starter/new-site.py ../business --domain example.com --site-root web
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--domain` | required | The site's main domain. The vhost conf, deploy path and deploy user are named after it. |
| `--alias` | none | Another domain that redirects to the site, with and without `www.`; repeat it for each. |
| `--canonical` | `www` | Serve the site at `www.<domain>`, or at `<domain>` with `apex`. Every other name gets a 301 to it. |
| `--name`, `--description` | the domain, the name | The page's title and its one-line description, in HTML as written. |
| `--site-root` | the repo root | Folder of the repo that holds the site. Only it is uploaded; the workflow and `.gitattributes` stay at the repo root. |
| `--skip-existing` | stop | Keep files that exist already. Without it, the run writes nothing when any exists, and lists them. |
| `--no-launch-tasks` | off | Keep only content and HSTS tasks for an automated launch. |
| `--no-www DOMAIN` | none | Omit the www name for this domain. |
| `--dry-run` | | List the files without writing them. |

Then work through the `[Sprint] Launch` tasks in the new `TASKS.md`. The DNS and edge steps depend on the server: the
operator fills in the "This server" section at the end of the new `AGENTS.md`.

Install the shared Apache settings first with `sudo /opt/site-hosting/scripts/site-apply-conf.sh --shared`.
Override individual headers after the Include in the site's conf, including HSTS after renewal.

## The template

[`template/repo/`](template/repo) goes to the repo root and [`template/site/`](template/site) to the site root; file
and folder names are templates too. The script copies `examples/AGENTS.md` as it is and adds a `CLAUDE.md` that points
to it.

- `{{name}}` is a value. `{{#if name}}...{{/if}}` keeps its contents only when the value is set: on lines of their
  own, the tags take their line breaks with them. GitHub's `${{ ... }}` passes through. A name without a value stops
  the run.
- Values: `domain`, `canonical`, `site_name`, `initial` (the favicon's letter), `description`, `deploy_user`,
  `redirect_name` and `redirect_aliases` (the names that redirect, for `ServerName` and `ServerAlias`), `domains` and
  `aliases` (lists for text), `site_root`, `site_path` (`<site-root>/`, or empty at the repo root), `in_folder` and
  `at_root` (conditions), `year`.

What it starts from:

- **The page** is a header, a hero, two sections and a footer, styled by one `site.css` with system fonts and a dark
  scheme. Nothing loads from another site, so the vhost's Content-Security-Policy can be strict.
- **The vhost conf** redirects every other name to the canonical one, sets security headers, revalidates HTML and CSS on
  every visit and caches assets for a week, compresses text, and logs the visitor's address instead of the edge's. It
  allows no `.htaccess` and follows no symlink, so an uploaded link can't serve files from outside the site. HSTS starts at one day: with HSTS, visitors can't click past an expired certificate, so the
  backlog raises it to a year after the first renewal.
- **Deploy** calls `deploy-rsync.yml@v1` and writes a deploy stamp outside the DocumentRoot. A site in a folder
  deploys only when that folder or the workflow changes.
- **Check live site** calls `check-site.yml@v1` to compare the canonical page with the deployed `html/index.html`.
  Manual runs always work. Set the repository variable `LIVE_CHECK` to `on` after launch.
