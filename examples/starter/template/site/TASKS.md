# Tasks

Status: id | priority | title #### description | blocked_by

## Done

## Todo

### [Sprint] Launch

{{#if launch}}
The steps of AGENTS.md "Adding a site", for `{{canonical}}`. Until Apache knows these names, it answers them with its first vhost, so DNS comes after the vhost is live. The certificate renews about 60 days after it is issued; HSTS stays at one day until then.

* [ ] 001 | P1 | [HUMAN] [OPS] Create the site on the server. #### On the server: `sudo a2enmod headers deflate remoteip`, `sudo /opt/site-hosting/scripts/site-apply-conf.sh --shared` for the settings that all sites share, then `sudo /opt/site-hosting/scripts/site-setup.sh {{domain}} --ssh-host <host GitHub connects to>`. It creates the user `{{deploy_user}}` and `/var/www/{{domain}}`, and prints the values for [#002], including a new private key. |

* [ ] 002 | P1 | [HUMAN] Add the deploy secrets in GitHub. #### Settings → Environments → `production`: `SSH_HOST`, `SSH_USER`, `SSH_KEY`, `SSH_KNOWN_HOSTS` from [#001]'s output, and `SSH_PORT` only if not 22. The key goes into `SSH_KEY` and nowhere else. | 001

* [ ] 003 | P1 | [OPS] Deploy and install the vhost conf. #### Run Actions → Deploy → Run workflow; it warns that the conf isn't applied. The user runs `sudo /opt/site-hosting/scripts/site-apply-conf.sh {{domain}}` on the server. Then check every name there: `for h in {{names}}; do printf '%-28s ' $h; curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' -H "Host: $h" http://127.0.0.1:880/; done` gives 200 for `{{canonical}}` and `301 https://{{canonical}}/` for every other name. | 002

* [ ] 004 | P1 | [OPS] Point DNS at the server and route the names at the edge. #### As AGENTS.md "This server" says, for {{names}}. Wait until `nslookup {{canonical}} 1.1.1.1` returns the server's address before the edge asks for a certificate: Let's Encrypt limits retries after failures. | 003

* [ ] 005 | P1 | [OPS] Check the site from outside. #### `https://` on every name gives the same codes as in [#003]: run its loop with `https://$h/` and no `Host` header. `000` means the certificate isn't ready yet: look at the edge's Traefik log. | 004

* [ ] 008 | P1 | [OPS] Enable Check live site after each successful deploy. #### Set the repository variable `LIVE_CHECK` to `on`. Run Actions → Check live site → Run workflow on `main` and confirm that `https://{{canonical}}/` matches `{{site_path}}html/index.html`. Check that the next successful Deploy starts a separate check. | 005

{{/if}}
* [ ] 006 | P2 | [FEATURE] Write the site's content. #### Replace the starter text in `html/index.html`, the colours in `html/site.css` and `html/assets/favicon.svg`. Add an `og:image` once there is one. |

* [ ] 007 | P3 | [OPS] Raise `Strict-Transport-Security` to a year after the first renewal. #### Once the certificate has renewed once, add `Header always set Strict-Transport-Security "max-age=31536000"` after each `Include` in `{{domain}}.conf`, push, and have the conf installed with `site-apply-conf.sh {{domain}}`. |{{#if launch}} 005{{/if}}

* [ ] 009 | P5 | _next_id: duplicate this line for a new task and bump this id |
