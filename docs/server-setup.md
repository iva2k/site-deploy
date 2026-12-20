# Server setup

This assumes Debian or Ubuntu with Apache 2.4 (the `/etc/apache2` layout and `a2ensite`). Apache listens on `127.0.0.1:8080`, and Traefik in front terminates TLS.

## Once per server

### 1. Apache modules and port

```bash
sudo a2enmod rewrite remoteip deflate expires
```

In `/etc/apache2/ports.conf`, set `Listen 127.0.0.1:8080`. Remove `Listen 80` if nothing else needs it. Then run `sudo systemctl restart apache2`.

### 2. Put the scripts on the server

The repo is public, so a plain clone works:

```bash
sudo git clone https://github.com/iva2k/site-hosting.git /opt/site-hosting
```

Update it later with `sudo git -C /opt/site-hosting pull`. Keep the clone root-owned, because the scripts run as root.

## Add a site

The examples below use `example.com`. Replace it with the site name everywhere.

### 1. Create the deploy user and directory

```bash
sudo /opt/site-hosting/scripts/site-setup.sh example.com --ssh-host <host>
```

`--ssh-host` is the name GitHub connects to, the same value you'll put in `SSH_HOST`. It defaults to the site name. The script:

- creates the user `deploy-example-com`. It can log in with a key only, has no sudo, and isn't in `www-data`.
- creates `/var/www/example.com`, owned by that user with group `www-data`. Directories get mode `2750` and files `0640`.
- generates an SSH key and authorizes it with `restrict`, which turns off forwarding and terminals but still allows rsync. It prints the private key once and doesn't store it.
- prints the server's host keys as `known_hosts` lines.

Running it again is safe. It resets ownership and modes and keeps the existing key.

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

- Copy [`examples/deploy.yml`](../examples/deploy.yml) to `.github/workflows/deploy.yml` and set `deploy_path` and `vhost_conf`.
- Add the vhost conf as `example.com.conf` at the repo root. Start from [`examples/example.com.conf`](../examples/example.com.conf).
- Copy [`examples/AGENTS.md`](../examples/AGENTS.md) unchanged to the site root, and add a `CLAUDE.md` next to it holding just `@AGENTS.md`. Put the site's own values in its README.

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

Route `example.com` and `www.example.com` to `http://127.0.0.1:8080`: add the domain to `apache.domains` in the edge config and deploy it with [`edge/deploy.py`](../edge/README.md). Its certificate comes from the domain's `tls_mode`.

## Change a vhost conf

Edit the conf in the site repo and push. The deploy run warns **Vhost conf not applied**. Then repeat step 5. Content and `.htaccess` changes don't need this step.

## Rotate a deploy key

```bash
sudo /opt/site-hosting/scripts/site-setup.sh example.com --ssh-host <host> --new-key
```

This replaces the user's authorized keys with a new key. Put the new private key in `SSH_KEY`.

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

**`Host key verification failed`.** The host in `SSH_KNOWN_HOSTS` must match `SSH_HOST` exactly. If the port isn't 22, the lines must start with `[host]:port`. To print them again, rerun `site-setup.sh` with the right `--ssh-host` and `--ssh-port`.

**rsync `Permission denied`, or Apache returns 403 after a deploy.** Something in the site directory has the wrong owner, group or mode, for example after copying files as root by hand. Rerun `site-setup.sh` to fix it.

**A deployed file doesn't change on the site.** Check the rsync output in the run. Files matched by `exclude` aren't uploaded, and server copies of excluded files aren't deleted either.
