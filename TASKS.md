# Tasks

Status: id | priority | title #### description | blocked_by

## Done

## Todo

### [Sprint] Edge: a neutral install directory

* [ ] 001 | P4 | [OPS] Give the edge a neutral default install directory. #### `edge/deploy.py`'s `--remote-dir` defaults to `~/blondie-edge`, a name left from where the edge started. Change the default to `~/site-edge` in `deploy.py` (its usage example too) and in `edge/README.md` (the options table, the setup and troubleshooting commands, and the volume name `site-edge_traefik-letsencrypt`). Say in the README that an existing install keeps working by passing its directory with `--remote-dir`: a new default would otherwise start a second stack beside it, with a new certificate volume. |

### [Sprint] Deploy users: keys that can only upload, and trees that aren't sites

* [ ] 003 | P2 | [FEATURE] Limit each deploy key to uploading its own tree. #### `site-setup.sh` authorizes a site's key with `restrict` alone, so the key, which lives in GitHub, can run any command on the server as the deploy user: whatever every local account can reach (services on loopback, files every account can read, the next local privilege escalation) is in reach of whoever gets the key. The workflow runs two commands: rsync's server side, uploading into `deploy_path`, and the vhost check's `cmp -s -- <deployed conf> /etc/apache2/sites-available/<name>.conf`. / Add `scripts/site-deploy-gate.sh <site dir>`, root-owned like the other scripts and named in the key's options: `restrict,command="<scripts dir>/site-deploy-gate.sh <site dir>"`. It reads `SSH_ORIGINAL_COMMAND` and runs only an rsync upload, through `rrsync -wo <site dir>` (rsync's own restricted wrapper, `/usr/bin/rrsync` on current Debian and Ubuntu), and exactly that `cmp` line, with the deployed path inside the site directory (no `..`) and the installed one in `sites-available`. rrsync anchors an absolute path at its own directory, so the gate first rewrites the upload's destination, which the workflow sends as the absolute `deploy_path`, to `/`; check that on the test site. Anything else is refused, with a message on stderr and a line in the journal (`logger`). Accepting today's `cmp` line keeps every `v1` caller working without a workflow change. / `site-setup.sh` writes new keys with the gate, and on a re-run puts the gate on an existing `restrict` key without replacing it; `--no-gate` leaves a key as it is. docs/server-setup.md: what a deploy key can do, and the gate. / Check on a test site: a deploy with the `v1` workflow, its vhost check included, works; with the key, `ssh … id`, a shell, a download (`rsync deploy-target:… .`) and a `cmp` naming a path outside the site are refused and logged; a re-run of `site-setup.sh` puts the gate on an older key, and a second re-run changes nothing. |

* [ ] 004 | P4 | [FEATURE] Let `site-setup.sh` prepare a deploy tree that isn't a site. #### A site repo may deploy a second tree with its own deploy user and GitHub environment, such as a private app's code that a service reads through group `www-data`, or pages that another site's vhost serves. `site-setup.sh <name>` makes that tree already, but its "Vhost conf" step then tells the operator to run `site-apply-conf.sh <name>` for a conf that doesn't exist. Add `--no-vhost`: skip that step and say why; the user, the tree, the key and the GitHub values stay as they are. docs/server-setup.md: a short section on a second tree for a site (its caller job leaves `vhost_conf` empty and names its own `environment`). / Check: `--no-vhost` on a new name prints no vhost step, and a re-run without it prints the step as before. |

* [ ] 005 | P5 | _next_id: duplicate this line for a new task and bump this id |
