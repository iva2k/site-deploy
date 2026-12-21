# Tasks

Status: id | priority | title #### description | blocked_by

## Done

## Todo

### [Sprint] Edge: a neutral install directory

* [ ] 001 | P4 | [OPS] Give the edge a neutral default install directory. #### `edge/deploy.py`'s `--remote-dir` defaults to `~/blondie-edge`, a name left from where the edge started. Change the default to `~/site-edge` in `deploy.py` (its usage example too) and in `edge/README.md` (the options table, the setup and troubleshooting commands, and the volume name `site-edge_traefik-letsencrypt`). Say in the README that an existing install keeps working by passing its directory with `--remote-dir`: a new default would otherwise start a second stack beside it, with a new certificate volume. |

* [ ] 002 | P5 | _next_id: duplicate this line for a new task and bump this id |
