# Server setup

This assumes Debian or Ubuntu with Apache 2.4 (the `/etc/apache2` layout and `a2ensite`). Apache listens on `127.0.0.1:880`, and Traefik in front terminates TLS. The port is below 1024, so only root may bind
it: on a higher one any local account could listen while Apache is stopped, and the edge would hand it every site's
requests.

## Once per server

From your machine, `python edge/deploy.py user@host --server-only` does steps 1 to 3 below over SSH. It also sets up key login first if you don't have it yet. It lists what it would change and asks before it changes anything. Run it again whenever you like: on a server that is set up it changes nothing, and when this repo has new commits it shows them, with their diff, before it updates `/opt/site-hosting`. Without `--server-only` it goes on to deploy the edge ([edge/README.md](../edge/README.md)), which needs Docker and its compose plugin on the server. Install them first: they are the one thing `deploy.py` doesn't set up (the edge's [Prerequisites](../edge/README.md#prerequisites) say how). It logs in as a user who can sudo, or as root. By hand:

### 1. Apache modules and port

After installing the checkout and enabling headers, review `site-hosting apache status`.
Run `sudo site-hosting apache install` to configure the loopback port, disable the default :80
vhost and install missing settings. It replaces the package's own mods-available/status.conf, but keeps
files you changed: `status` and `install` then exit 3. Review them with `status` before using `--reinstall`
to replace them with backups. Use `--page FILE` for a custom parking page, which later runs keep.
A `Listen` on the port in another Apache file is kept too. Test the inventory and the fallback vhost with `site-hosting apache test`.


```bash
sudo a2enmod rewrite remoteip deflate expires
```

In `/etc/apache2/ports.conf`, set `Listen 127.0.0.1:880`. Remove `Listen 80` if nothing else needs it. Then run `sudo systemctl restart apache2`.

A server set up with the earlier `127.0.0.1:8080` moves without a break: add `Listen 127.0.0.1:880` next to it; deploy
every site's vhost with both ports (`<VirtualHost *:8080 *:880>`); set the edge config's `apache.url` to
`http://127.0.0.1:880` and deploy the edge; then drop 8080 from `ports.conf` and the vhosts. The edge's server step
keeps whichever port `apache.url` names.

### 2. Put the scripts on the server

The repo is public, so a plain clone works:

```bash
sudo git clone https://github.com/iva2k/site-hosting.git /opt/site-hosting
```

Keep the clone root-owned, because the scripts run as root. To update it, read the release diff before switching (or let `edge/deploy.py` show you):

```bash
sudo git -C /opt/site-hosting fetch
sudo git -C /opt/site-hosting diff HEAD v1.0.0
sudo git -C /opt/site-hosting checkout --detach v1.0.0
```

### 3. rsync and rrsync

Deploys need rsync on the server, and each deploy key's gate needs `/usr/bin/rrsync`, rsync's restricted wrapper, which rsync 3.2.4 and newer install. It is a Python script:

```bash
sudo apt install rsync python3
ls -l /usr/bin/rrsync
```

## Check a site

`site-hosting check example.com` checks the site and its aliases. Omit the name to check them all.
TLS checks use the system trust store and flag certificates with less than 14 days left.
Names must give 200 or redirect directly with 301 to the canonical HTTPS URL.
Header checks report custom CSP settings. The vhost and deploy checks need `sudo -v` or root
to compare the enabled conf, DEPLOY.json and the served page with deployed files.
Use `--only cert,names,headers` for a workstation or `--json` for an array of results.
Exit 0 means healthy, 1 a difference, 2 an incomplete check (including a skipped privileged area).
Requests on the server use its own DNS and routes. The outside view comes from check-site.yml.

## Add a site

Run `site-hosting plan example.com`, then `site-hosting add example.com` as the operator on the server.
Omit the domain to select a pending site. Bring up DNS and edge certificates first, using the parking vhost.
Install a recent GitHub CLI from GitHub's apt repository (check `gh variable --help`), configure a GitHub
SSH push key, git user.name and user.email, and use a login session with XDG_RUNTIME_DIR on tmpfs.
Use an account with repository creation, workflow and environment administration rights. Sign out of gh
first and unset token variables. The command uses browser device login and deletes the temporary login
and deploy key directories on exit. Review the file list before publishing and read the Apache diff.
Repositories default to private. Use --public only without --server-notes. Existing site files stay in place.
For an interrupted launch repeat the command with the same options. Use `site-hosting apply-conf`
to review changed vhosts. A site with conf_command prints its own installer for you to run.

### Manual setup

The examples below use `example.com`. Replace it with the site name everywhere.

### 1. Create the deploy user and directory

```bash
sudo /opt/site-hosting/scripts/site-setup.sh example.com --ssh-host <host>
```

`--ssh-host` is the name GitHub connects to, the same value you'll put in `SSH_HOST`. It defaults to the site name. The script:

- creates the user `deploy-example-com`. It can log in with a key only, has no sudo, and isn't in `www-data`.
- creates `/var/www/example.com`, owned by that user with group `www-data`. Directories get mode `2750` and files `0640`.
- generates an SSH key and authorizes it with `restrict`, which turns off forwarding and terminals, and with `site-deploy-gate.sh` as its forced command, so the key can upload into `/var/www/example.com` and do nothing else (see [What a deploy key can do](#what-a-deploy-key-can-do)). It prints the private key once and doesn't store it.
- prints the server's host keys as `known_hosts` lines.

Running it again is safe. It resets ownership and modes, keeps the existing key, and puts the gate on that key if it has none.

### 2. Add the secrets in GitHub

In the site repo, open **Settings → Environments → New environment**, name it `production`, and add these secrets from the script's output:

| Secret | Value |
| --- | --- |
| `SSH_HOST` | as passed to `--ssh-host` |
| `SSH_USER` | `deploy-example-com` |
| `SSH_KEY` | the private key, `BEGIN` and `END` lines included |
| `SSH_KNOWN_HOSTS` | the host key lines |
| `SSH_PORT` | only if not 22 |

The site's deploy key belongs in this secret and nowhere else: not in your `~/.ssh`, and not in any other GitHub setting. It is separate from the key you use to push to GitHub and from your own login to the server.

A private repo calling this public workflow needs the default **Settings → Actions → General** setting, which allows all actions and reusable workflows. If you've restricted it, allow `iva2k/site-hosting`.

### 3. Add the workflow and vhost conf to the site repo

A new site: run [`examples/starter/new-site.py`](../examples/starter/README.md), which writes the workflow, the vhost conf
`example.com.conf`, the page, the README with the site's values, and [`examples/AGENTS.md`](../examples/AGENTS.md)
with a `CLAUDE.md`. An existing site: take the files it lacks from the starter's template and fill in its values.

### 4. Deploy

Push to `main`. The Deploy run uploads the site and warns that the vhost conf isn't installed yet.

### 5. Install the vhost conf

```bash
sudo /opt/site-hosting/scripts/site-apply-conf.sh example.com
```

The script:

1. Reads the deployed conf as the site's deploy user.
2. Shows the whole file the first time, and a diff against the installed copy after that.
3. Flags directives that can reach beyond the site.
4. Asks before installing.
5. Installs a root-owned copy in `sites-available`, enables the site, runs `apache2ctl configtest` and reloads Apache. If configtest fails, it puts the previous conf back.

### 6. Route the site in Traefik

Route `example.com` and `www.example.com` to `http://127.0.0.1:880`: add the domain to `apache.domains` in the edge config and deploy it with [`edge/deploy.py`](../edge/README.md). Its certificate comes from the domain's `tls_mode`.

## A second tree for a site

A site repo can deploy a second tree with its own deploy user, such as a private app's code that a service reads through group `www-data`, or pages that another site's vhost serves. Prepare it under a name of its own, with `--no-vhost`:

```bash
sudo /opt/site-hosting/scripts/site-setup.sh example.com-app --ssh-host <host> --no-vhost
```

This makes the user `deploy-example-com-app`, the directory `/var/www/example.com-app` and a gated key, as for a site, and skips the vhost step, since the tree has no conf of its own. In the site repo, put that user's secrets in a second environment, such as `app`, and add a second job to the caller workflow. The job names that environment and leaves out `vhost_conf`:

```yaml
  deploy-app:
    uses: iva2k/site-hosting/.github/workflows/deploy-rsync.yml@v1
    with:
      deploy_path: /var/www/example.com-app
      source: app
      environment: app
    secrets:
      SSH_HOST: ${{ secrets.SSH_HOST }}
      SSH_USER: ${{ secrets.SSH_USER }}
      SSH_KEY: ${{ secrets.SSH_KEY }}
      SSH_PORT: ${{ secrets.SSH_PORT }}
      SSH_KNOWN_HOSTS: ${{ secrets.SSH_KNOWN_HOSTS }}
```

## Shared settings

Before the first starter vhost, run `site-hosting apply-conf --shared` or
`sudo /opt/site-hosting/scripts/site-apply-conf.sh --shared`. Read the diff carefully.
The installed copy at /etc/apache2/site-hosting/static-site.conf affects every vhost that includes it.
Put site-specific header overrides after Include and raise HSTS only after a successful renewal.
The installer tests the complete Apache configuration and restores the previous copy on failure.

## Change a vhost conf

Edit the conf in the site repo and push. The deploy run warns **Vhost conf not applied**. Then repeat step 5. Content and `.htaccess` changes don't need this step.

## Rotate a deploy key

Run `site-hosting new-key example.com` with the same login prerequisites as add. It authorizes the
new public key alongside the old one and removes the others only after a successful deploy of main.
After an interruption run new-key again to complete rotation. For manual rotation with an external
ed25519 key, use site-setup.sh --public-key FILE, then --only-key FILE after proving the new key.

```bash
sudo /opt/site-hosting/scripts/site-setup.sh example.com --ssh-host <host> --new-key
```

This replaces the user's authorized keys with a new key, which gets the gate. Put the new private key in `SSH_KEY`.

## What a deploy key can do

A site's deploy key is stored in GitHub, so plan for it to leak. `site-setup.sh` authorizes it like this:

```text
restrict,command="/opt/site-hosting/scripts/site-deploy-gate.sh /var/www/example.com" ssh-ed25519 AAAA... github-actions deploy example.com
```

`restrict` turns off forwarding and terminals. `command=` makes sshd run the gate, as the deploy user, whatever command the client asks for. The gate reads the request and lets through only the two commands the deploy workflow runs:

- an rsync upload into `/var/www/example.com` or a directory under it. It runs through `rrsync -wo`, rsync's own restricted wrapper, which allows writing only, inside that directory. Its `-munge` option disables uploaded symlinks (see below).
- `cmp -s -- <file under /var/www/example.com> /etc/apache2/sites-available/<same name>`, the workflow's vhost check.

Everything else is refused with a message (`site-deploy-gate: refused: ...`) and a line in the journal. That includes a shell, any other command, `scp` and `sftp`, a download, and a path outside the site directory. To see the refusals:

```bash
sudo journalctl -t site-deploy-gate
```

Without the gate, a key with `restrict` alone can run any command as the deploy user. Then whoever holds the key can reach whatever every local account can: services on loopback, files every account can read, and the next local privilege escalation.

- **Symlinks don't work in a deployed tree:** otherwise one could make Apache serve any file it can read, other sites' included. The gate stores each uploaded link with `/rsyncd-munged/` before its target, so it leads nowhere. The first deploy through a gate that does this also changes the links already there. The starter's vhost conf follows no symlink either (`Options -FollowSymLinks`, on the site directory as well as on `html/`), which also covers a key without the gate; give an older site's conf the same lines, after two checks. Rewrite rules inside `<Directory>` or in `.htaccess` need symlinks on, and without them Apache answers 403 for everything there: move those rules to the `<VirtualHost>` level first, where they work either way. And `AllowOverride All` or `Options` lets an uploaded `.htaccess` turn symlinks back on: leave `Options` out of `AllowOverride`, and take any `Options` line out of `.htaccess`, or the site answers 500. Commit a copy of the file instead of a link. This applies to a second tree too.
- **Keys made before the gate:** run `site-setup.sh` again. It puts the gate on a key that has `restrict` alone and keeps the key itself, so `SSH_KEY` stays as it is. It leaves lines with other options alone and warns about them. A second run changes nothing.
- **`--no-gate`:** leaves an existing key as it is, and gives a new key `restrict` alone. Use it only for a key that must do more than deploy.
- **A key that may have leaked:** the gate can't undo what the key did before it had one. Rotate the key (`--new-key`), and look over the deploy user's home directory (`~/.ssh`, `~/.bashrc`, `~/.profile`), which a key without the gate could change.
- **A change to the workflow** that runs other commands on the server needs the same change in the gate, or the gate refuses those commands.
- **The deploy user's home** must lie outside the site directory, or an upload could rewrite its `~/.ssh` and get past the gate. A user `site-setup.sh` creates has its home in `/home`; for an existing account given with `--user`, the script checks this and stops.

## Remove a site

```bash
sudo a2dissite example.com && sudo systemctl reload apache2
sudo rm /etc/apache2/sites-available/example.com.conf
sudo userdel -r deploy-example-com
sudo rm -rf /var/www/example.com
```

Then remove the Traefik route and delete the repo's `production` environment.

## Troubleshooting

**`Permission denied (publickey)`.** Check these, then look at `sudo journalctl -u ssh -n 50` on the server for the reason sshd gives:

- `SSH_USER` must be the site's deploy user.
- `SSH_KEY` must hold the whole private key.
- If sshd uses `AllowUsers` or `AllowGroups`, the user must be listed.

**`Host key verification failed`.** The host in `SSH_KNOWN_HOSTS` must match `SSH_HOST` exactly. If the port isn't 22, the lines must start with `[host]:port`. To print them again, rerun `site-setup.sh` with the right `--ssh-host` and `--ssh-port`. If you use `ssh-keyscan` instead, check that it printed key lines and not only `#` comments: the old copy in Windows (`C:\Windows\System32\OpenSSH`) can fail against a recent server with `choose_kex: unsupported KEX method` and print no keys. Use the one in Git Bash or WSL.

**`site-deploy-gate: refused: ...` in a deploy run.** The deploy key asked for something other than the workflow's upload or vhost check. Usually `deploy_path` isn't the directory `site-setup.sh` was run for (`/var/www/<name>`) or a directory under it. `sudo journalctl -t site-deploy-gate` shows what was asked. `refused: /usr/bin/rrsync is missing` means the server needs rsync 3.2.4 or newer (see [rsync and rrsync](#3-rsync-and-rrsync)).

**`Connection timed out`.** See [below](#connection-timed-out).

**rsync `Permission denied`, or Apache returns 403 after a deploy.** Something in the site directory has the wrong owner, group or mode, for example after copying files as root by hand. Rerun `site-setup.sh` to fix it.

**A symlink in the site repo gives 403 or 404, or points to `/rsyncd-munged/...` on the server.** Deploys disable symlinks on purpose (see [What a deploy key can do](#what-a-deploy-key-can-do)). Commit a copy of the file instead.

**A deployed file doesn't change on the site.** Check the rsync output in the run. Files matched by `exclude` aren't uploaded, and server copies of excluded files aren't deleted either.

### Connection timed out

`ssh: connect to host ... port ...: Connection timed out` in the **Connect** step means that packets were dropped before any login. The key and `SSH_KNOWN_HOSTS` aren't involved: a bad key fails at once with `Permission denied`, and a wrong host key with `Host key verification failed`. `Connection refused` is different too: the server answered, but nothing listens on that port.

The workflow already works around the usual causes:

- **One connection for the whole job.** Rate limiters such as `ufw limit ssh`, fail2ban and iptables' `recent` module drop an address that opens several connections in a short time, which shows as a timeout on the second or third one. The **Connect** step opens one connection (OpenSSH's `ControlMaster`), and the upload and the vhost check reuse it. Keepalives every 30 seconds hold it open.
- **Three attempts**, with a 15-second timeout each and 10 seconds between them. GitHub's runners change addresses, and now and then one meets a network drop or a limiter.
- **`SSH_KNOWN_HOSTS` avoids more connections.** Without it, the job runs `ssh-keyscan`, which opens about five of its own. Set the secret.

A firewall rule of your own should count new connections, not traffic: the job is a single connection however much it uploads.

If all three attempts fail, something is blocking the runner. Check in this order:

1. **From your own machine**, is the port reachable at all? If this hangs too, the cause is the server or its network, not GitHub:

   ```bash
   nc -vz <host> <port>
   ssh -v -o ConnectTimeout=10 <you>@<host> true
   ```

2. **The provider's firewall.** If your address connects and the runner's doesn't, look for a cloud firewall or security group that allows only some addresses. It is set in the provider's console, and no command on the server shows it. GitHub publishes its runners' ranges:

   ```bash
   curl -s https://api.github.com/meta | jq -r '.actions[]'
   ```

3. **fail2ban.** It writes firewall rules of its own, even when `ufw status` says `inactive`, and a ban that drops packets looks like a timeout. In its default `normal` mode the `sshd` jail counts only failed logins, which a working deploy doesn't have. In `aggressive`, `ddos` or `extra` mode it also counts connections closed before login, such as those of `ssh-keyscan`, and can ban a runner. Bans often last only 10 minutes, so the list may be empty by the time you look; check the mode too:

   ```bash
   sudo fail2ban-client status sshd
   sudo grep -rE 'mode|maxretry|bantime|findtime' /etc/fail2ban/jail.local /etc/fail2ban/jail.d/
   ```

   Set the jail back to `normal`, or add GitHub's ranges to `ignoreip`. `normal` is the cleaner fix.

4. **What sshd saw** when the job ran:

   ```bash
   sudo journalctl -u ssh --since '2 hours ago' | tail -40
   ```

   `Accepted publickey for deploy-...` means that the connection arrived, and the cause is elsewhere. No line from an unknown address at that time means that it was dropped on the way: go back to 2 and 3.

For more detail, set the variable `DEPLOY_SSH_DEBUG` to `1` in the site repo, or rerun the job with debug logging. The step **Connect, upload and check the vhost conf** then shows the expected and live host key fingerprints and a verbose log of the last attempt. It runs `ssh-keyscan`, whose extra connections can themselves trip a rate limiter or an `aggressive` fail2ban jail, so unset the variable when you're done.
