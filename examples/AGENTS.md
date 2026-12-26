# Working in a website repo

<!-- Shared part: everything above the "This server" marker comes from iva2k/site-hosting's examples/AGENTS.md. Keep
     it unchanged in every site repo and edit it there. Everything below the marker belongs to this repo: how the
     server this site runs on is operated, and which private repos this repo may name. Facts about the site itself go
     in the README.md next to this file. A CLAUDE.md next to it holds just "@AGENTS.md". -->

This repo is (or contains) a static website deployed with [iva2k/site-hosting](https://github.com/iva2k/site-hosting):
GitHub Actions upload it to its server, where Apache serves it on `127.0.0.1:880` behind site-hosting's edge
(Traefik), which terminates TLS. The site's own values (domains, deploy user, what is deployed, anything unusual) are in
the **README.md next to this file**; work is tracked in `TASKS.md` ([Backlog](#backlog-tasksmd-and-changelogmd)). How the server is run is in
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

## Backlog: TASKS.md and CHANGELOG.md

Work is tracked in plain Markdown files with one task per line and sprints as headers, a format that backlog tools
can read and write and that people edit by hand. Keep to it exactly: a tool parses every line.

- **Files:** `TASKS.md` (open work and finished sprints awaiting archive), `DONE_TASKS.md` (archived sprints,
  verbatim) and `CHANGELOG.md` (one line per archived task). They sit at the repo root; in a repo that holds more than
  this site (the site root is a subfolder), they sit in the site root, next to this file. `README.md` holds how
  things work, never open work.
- **`TASKS.md` layout:** the title, the `Status:` legend, `## Done` (finished sprints) and `## Todo` (open
  sprints), ending with the `_next_id` marker row:

  ```markdown
  # Tasks

  Status: id | priority | title #### description | blocked_by

  ## Done

  ### [Sprint3 2026-1220] [REVIEWED 2026-1221 <reviewer>] Title of a finished sprint

  * [x] 007 | P2 | [FEATURE] What was built. #### Details. RESULT 2026-1220: what was done and how it was checked. |

  ## Todo

  ### [Sprint4 2026-1221] [TO_REVIEW 009] Title of a sprint in progress

  Preamble: the context, evidence and decisions its tasks share.

  * [x] 009 | P1 | [BUG] A finished task. #### ... RESULT 2026-1221: ... |

  * [ ] 010 | P2 | [OPS] An open task. #### What to do and how to check it. | 009

  ### [Sprint5] Title of a sprint planned next, not started yet

  * [ ] 011 | P3 | [HUMAN] An action or decision for the user. #### ... |

  ### [Sprint] Title of a sprint not planned yet

  * [ ] 012 | P4 | [DOCS] A task for later. #### ... |

  ### [Parked]

  * [ ] 013 | P5 | [IDEA] An idea kept for later. #### ... |

  * [ ] 014 | P5 | _next_id: duplicate this line for a new task and bump this id |
  ```

- **Task row:** one line: `* [ ] <id> | P<1-5> | [TAG] ... Title. #### details | <blocked_by ids>`. The checkbox is
  `[x]` once done. IDs are three-digit numbers and never reused; take the `_next_id` row's ID for a new task and bump
  that row, which stays the last row of `## Todo`. P1 is the most urgent. Leading tags say the kind: `[FEATURE]`,
  `[BUG]`, `[OPS]` (server work), `[DOCS]`, `[DESIGN]` (a decision with options), `[HUMAN]` (only the user can do it:
  an account, a payment, a secret, a sign-in), `[IDEA]`. Everything after ` #### ` is the details, still on the
  same line: write line breaks as ` / `. `blocked_by` lists the IDs that must be done first, comma-separated. Refer to
  a task as `[#012]`.
- **Blockers in other repos:** when a task waits for another repo's task, `blocked_by` lists that task as
  `<name>#<id>`, next to this file's own IDs: `009, example.com#012, owner/repo#034`. `<name>` is the site's main
  domain if the other backlog is a site's, else the repo's `owner/repo`. Always list such a blocker there, not only in
  the title or details; where the text mentions another repo's task, use the same form.
  - Before starting the task, look the blocker up in the other repo's backlog. A tool that reads this file can't see
    it and counts it as open, so remove the entry once that task is done.
  - When you finish a task that another repo's task waits for, tell the user which one it unblocks.
- **Spacing:** one blank line between task rows, between changelog lines, and before and after every header and
  preamble paragraph, and never two in a row. A row wraps to several lines on screen; the blank line keeps rows
  apart for a reader, and Markdown renders it the same.
- **Sprints:** each level-3 header is a sprint, and the rows under it are its tasks. A sprint not started is
  `[Sprint]`, or `[Sprint<N>]` once its place in the plan is set. When its first task starts, it becomes
  `[Sprint<N> <YYYY-MMDD>]` with today's date: it keeps its planned number, or else takes the next one. Numbers are
  never reused. A paragraph under the header is its preamble. Headers without a sprint tag, such as `### [Parked]` and
  `### [Declined]`, only group rows and are never archived.
- **Review state:** finishing a task sets `[TO_REVIEW <id>]` right after the sprint tag (replacing any other review
  tag). When the user has reviewed the finished work, the tag becomes `[REVIEWED <YYYY-MMDD> <reviewer>]`, with the
  user's name or the reviewing model's id. A sprint moves under `## Done` once every task in it is done and it is
  reviewed.
- **Finishing a task:** tick it, append `RESULT <YYYY-MMDD>: ...` to its details (what changed, how it was checked,
  what the user still has to run), and set the sprint's review tag.
- **Archiving** (when the user asks): move a reviewed sprint from `## Done` to `DONE_TASKS.md` verbatim, and add to
  the top of `CHANGELOG.md` its header line without review tags as `## [Sprint<N> <YYYY-MMDD>] Title`, then one
  `* [#id] Title` line per task (the title without tags or details). `DONE_TASKS.md` starts with `# Done Tasks`, the
  same `Status:` line and one `## Done` section; `CHANGELOG.md` starts with `# Changelog`.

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
`AllowOverride` permits (`None` in the starter's conf, which keeps every rule in the reviewed conf).

**Check live site** runs separately once enabled. After a successful deploy on `main`, it compares the canonical
HTTPS response with a file at the deployed commit. A red check leaves the successful deploy green. Nothing was
rolled back. Read the check's job summary for the URL, commit and each attempt's result. Run it manually to
check the selected ref again without deploying.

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
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' -H 'Host: www.<domain>' http://127.0.0.1:880/
```

A name that reaches Apache without a vhost of its own gets Apache's first vhost, which is some other site unless the
server has a parking vhost. So the vhost goes live before DNS points at the server.

## site-hosting: workflow, server scripts, edge

- Server setup, adding a site, key rotation and troubleshooting: `docs/server-setup.md`. A new site comes from
  `examples/starter/` (`new-site.py`), which copies this file. The edge (Traefik, its certificates and `deploy.py`)
  is documented in `edge/README.md`, including certificate trouble.
- Site repos call the workflows at `v1`. Make changes in site-hosting on a branch, open a pull request and
  merge after Lint and Test pass. Only a separately approved manual CI release on `main` moves `v1`.
  See site-hosting's README "Versioning" for the rehearsal and rollback. Breaking changes get `v2`.
- `/opt/site-hosting` on the server is root-owned and its scripts run as root. Update it only after the user has read
  the diff: `sudo git -C /opt/site-hosting diff HEAD v1.0.0` after a fetch, then `checkout --detach v1.0.0` (use the reviewed release).
- Each site's deploy key lives only in that repo's `production` environment secret `SSH_KEY`. Never copy it anywhere
  else, and never handle it yourself: the user pastes it into GitHub or runs `site-hosting add` or `new-key` to transfer it directly.
- **The edge** routes a domain and gets its certificate only when the server's edge config lists it. A deploy of the
  edge rewrites the server's `routes.yml`, so a domain missing from that config loses its route: render first
  (`edge/deploy.py --render-only`), diff against the server, and deploy only after the user has read the diff.
  Extra routes for one site (an ops console, say) are separate files next to `routes.yml`; a deploy leaves them alone.

## Adding a site

On a prepared server the operator can use `site-hosting plan` and `site-hosting add` with a site inventory.
Set up DNS, routing and certificates first for this path. The steps below cover a manual launch.

In this order; each step's details are in the repo that owns it.

1. **Site repo:** `examples/starter/new-site.py` writes it: site root with `html/`, `<domain>.conf`, the workflow,
   this file plus `CLAUDE.md`, a README with the site's values (domains, canonical name, deploy user, deploy path,
   what is excluded, Apache modules) and a `TASKS.md` whose Launch sprint is these steps.
2. **Server** (user): `sudo a2enmod <modules the conf needs>`, once per server
   `sudo /opt/site-hosting/scripts/site-apply-conf.sh --shared`, then
   `sudo /opt/site-hosting/scripts/site-setup.sh <domain> --ssh-host <host GitHub connects to>`.
3. **GitHub** (user): `production` environment secrets `SSH_HOST`, `SSH_USER`, `SSH_KEY`, `SSH_KNOWN_HOSTS` from the
   script's output; `SSH_PORT` only if not 22.
4. **Deploy and install the vhost:** run the workflow, then `site-apply-conf.sh <domain>` (user). Check every name
   with the `curl -H 'Host: ...'` line above: the canonical name gives 200, every other name 301 to it.
5. **DNS and the edge:** as [This server](#this-server) says. Wait until public DNS (`nslookup www.<domain> 1.1.1.1`)
   returns the server's address before the edge requests a certificate: Let's Encrypt limits retries after failures.
6. **Check from outside:** `https://` on every name gives the same codes as step 4. `000` means the certificate isn't
   ready yet: look at the edge's Traefik log.
7. **Enable Check live site** by setting the repository variable `LIVE_CHECK` to `on`.
   Check the first run against the canonical URL.

<!-- ===== This server: below this line, this repo's own part; above it, site-hosting's examples/AGENTS.md. ===== -->

## This server

Describe here the server this site runs on: how to reach it and its limits, the repo that owns its operation (DNS,
the edge's config, server rules) and the steps it adds to [Adding a site](#adding-a-site), and the private repos this
repo may name. Until then: none.
