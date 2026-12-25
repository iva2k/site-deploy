# Working in this repo

Shared hosting for static sites: the reusable deploy workflow, the server scripts (`scripts/`), the edge (`edge/`,
Traefik and its deploy) and the templates site repos copy (`examples/`). The README says how the pieces fit.

## Rules

- **This repo is public, and names only public repos.** Code, docs, comments, examples and commit messages name no
  private repo, no particular server and no particular operator's setup. A server's own config, secrets and
  operation live with whoever runs it; describe them here only in general terms ("the server", "the edge config").
  One exception: `site-hosting-dummy`, the private repo of the dummy site that rehearses releases. It belongs to this
  repo, so the backlog and commands may name it, but not its domain or server.
- **Nothing server-specific.** Host names, users, keys, addresses and domain lists come from the caller: the site
  repo's workflow inputs and secrets, or the edge's `--config` and `--env-file`.
- **`examples/AGENTS.md` is shared:** site repos keep everything above its "This server" marker unchanged and write
  their own part below it. Edit the shared part here, and keep it server-agnostic.
- **Callers pin `@v1`.** Push a branch and open a pull request. Merge after Lint and Test pass. Moving `v1`
  requires a separate manual CI run on `main` with explicit release approval. Check README "Versioning"
  for the cross-repo rehearsal and rollback. A breaking change gets `v2`.
- `scripts/` run as root on servers: keep them small, reviewed, and passing `shellcheck` (CI's Lint job).
- Use LF line endings.
- Commit and push only when the user asks.
- Work is tracked in `TASKS.md`, `DONE_TASKS.md` and `CHANGELOG.md` at the repo root, in the format and with the rules
  of [examples/AGENTS.md](examples/AGENTS.md), "Backlog: TASKS.md and CHANGELOG.md".
- **Human steps** are tasks of their own, tagged `[HUMAN]`, never a sentence inside another task; the tasks that need
  the step name it in `blocked_by`. When the commands are known, the details give each as one short line:
  - `CMD:` what the user runs, joined with `&&` (or `;`), so that exit code 0 means it worked.
  - `CHECK:` a read-only command whose exit code 0 means that the step is done. Agents run it to see whether they may go
    on, and tick the task when it passes. They never run `CMD:` themselves, unless asked specifically to do it.

  Both are for Bash (Git Bash on Windows) at the top of this repo, and run as they stand: a command reads a value that
  is known or written down somewhere from there, and a tool finds out what it can work on. Leave a `<...>` to fill in
  only for a choice that nobody has made yet. No pipe character, which separates a task's columns. Split a step whose
  line gets long into two tasks; don't write a script only for it, since someone would have to remove it. A script used
  in one exits with an error code when it fails.
