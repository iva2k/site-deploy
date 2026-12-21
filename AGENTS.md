# Working in this repo

Shared hosting for static sites: the reusable deploy workflow, the server scripts (`scripts/`), the edge (`edge/`,
Traefik and its deploy) and the templates site repos copy (`examples/`). The README says how the pieces fit.

## Rules

- **This repo is public, and names only public repos.** Code, docs, comments, examples and commit messages name no
  private repo, no particular server and no particular operator's setup. A server's own config, secrets and
  operation live with whoever runs it; describe them here only in general terms ("the server", "the edge config").
- **Nothing server-specific.** Host names, users, keys, addresses and domain lists come from the caller: the site
  repo's workflow inputs and secrets, or the edge's `--config` and `--env-file`.
- **`examples/AGENTS.md` is shared:** site repos keep everything above its "This server" marker unchanged and write
  their own part below it. Edit the shared part here, and keep it server-agnostic.
- **Callers pin `@v1`.** Test a workflow change from a branch on one site first, then move the tag; a change that
  breaks callers gets `v2` (README, "Versioning").
- `scripts/` run as root on servers: keep them small, reviewed, and passing `shellcheck` (the Lint workflow).
- Use LF line endings.
- Commit and push only when the user asks.
- Work is tracked in `TASKS.md`, `DONE_TASKS.md` and `CHANGELOG.md` at the repo root, in the format and with the rules
  of [examples/AGENTS.md](examples/AGENTS.md), "Backlog: TASKS.md and CHANGELOG.md".
