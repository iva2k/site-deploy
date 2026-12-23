#!/usr/bin/env bash
#
# What a site's deploy key may run on the server. site-setup.sh names this
# script as the key's forced command in the deploy user's authorized_keys:
#
#   restrict,command="/opt/site-hosting/scripts/site-deploy-gate.sh /var/www/example.com" ssh-ed25519 ...
#
# sshd then runs it, as the deploy user, in place of the command the client
# sent, which it puts in SSH_ORIGINAL_COMMAND. Two commands get through, the
# two the deploy workflow (deploy-rsync.yml) runs:
#
#   rsync --server ... . <site dir>[/<subdir>]/
#       An upload into the site directory, run through rrsync -wo: rsync's own
#       restricted wrapper, write-only and confined to the site directory.
#       -munge stores an uploaded symlink with /rsyncd-munged/ before its
#       target, so it leads nowhere and can't make Apache serve files outside
#       the site.
#   cmp -s -- <site dir>/<path>/<name> /etc/apache2/sites-available/<name>
#       The workflow's vhost check.
#
# Anything else (a shell, another command, a download, a path outside the site
# directory) is refused, with a message on stderr and a line in the journal:
# journalctl -t site-deploy-gate. Change the workflow's commands and this
# script together.

set -euo pipefail
export LC_ALL=C

prog=site-deploy-gate
rrsync=/usr/bin/rrsync
avail_dir=/etc/apache2/sites-available
cmd=${SSH_ORIGINAL_COMMAND-}
client=${SSH_CONNECTION:-unknown}
client=${client%% *}

# refuse REASON: say why on stderr, log it with what was asked, and stop.
refuse() {
  local shown=${cmd//[^[:print:]]/?}
  echo "$prog: refused: $1" >&2
  logger -t "$prog" -p auth.warning -- \
    "refused for $(id -un) from $client: $1: ${shown:0:300}" 2>/dev/null || true
  exit 1
}

# in_site PATH: PATH is the site directory or a path under it, in plain
# characters, without "." or ".." components.
in_site() {
  [[ $1 =~ ^(/[A-Za-z0-9._-]+)+/?$ ]] &&
    [[ /$1/ != */./* && /$1/ != */../* ]] &&
    { [ "${1%/}" = "$site_dir" ] || [[ $1 == "$site_dir"/* ]]; }
}

if [ $# -ne 1 ] || ! [[ $1 =~ ^(/[A-Za-z0-9._-]+)+$ ]]; then
  refuse "authorized_keys names the gate without one site directory (got: $*)"
fi
site_dir=$1

[ -n "$cmd" ] || refuse "no command: this key only deploys"
[[ $cmd =~ ^[[:print:]]+$ ]] || refuse "unprintable characters in the command"
read -r -a words <<< "$cmd"
n=${#words[@]}
[ "$n" -gt 0 ] || refuse "no command: this key only deploys"

case ${words[0]} in
  rsync)
    if [ "$n" -lt 4 ] || [ "${words[1]}" != --server ]; then refuse "not an rsync upload"; fi
    dots=0
    for w in "${words[@]}"; do
      [ "$w" != --sender ] || refuse "downloads are not allowed"
      [ "$w" != . ] || dots=$((dots + 1))
    done
    if [ "$dots" != 1 ] || [ "${words[n-2]}" != . ]; then
      refuse "not an rsync upload to one destination"
    fi
    dest=${words[n-1]}
    in_site "$dest" || refuse "upload outside $site_dir"
    [ -x "$rrsync" ] || refuse "$rrsync is missing on the server (rsync 3.2.4 or newer ships it)"
    # rrsync reads a path with a leading / as relative to its own directory, so
    # the absolute path the workflow sends becomes / plus whatever follows the
    # site directory.
    rest=${dest#"$site_dir"}
    words[n-1]=/${rest#/}
    SSH_ORIGINAL_COMMAND=${words[*]}
    export SSH_ORIGINAL_COMMAND
    exec "$rrsync" -wo -munge "$site_dir"
    ;;
  cmp)
    if [ "$n" != 5 ] || [ "${words[1]}" != -s ] || [ "${words[2]}" != -- ]; then
      refuse "not the vhost check"
    fi
    deployed=${words[3]}
    installed=${words[4]}
    if ! in_site "$deployed" || [[ $deployed == */ || $deployed == "$site_dir" ]]; then
      refuse "vhost check of a file outside $site_dir"
    fi
    [ "$installed" = "$avail_dir/${deployed##*/}" ] ||
      refuse "vhost check against a file other than $avail_dir/${deployed##*/}"
    exec cmp -s -- "$deployed" "$installed"
    ;;
  *)
    refuse "not a deploy command"
    ;;
esac
