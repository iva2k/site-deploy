#!/usr/bin/env bash
#
# Prepare the server for one site deployed with site-hosting. Run as root:
#
#   sudo site-setup.sh example.com [--ssh-host HOST]
#
# Creates or repairs:
#   - deploy-<site>: the site's deploy user. Key-only login, no sudo, and not
#     in www-data, so it can't read other sites.
#   - /var/www/<site>: owned by that user, group www-data, setgid; directories
#     2750, files 0640. Apache reads it through the group; nobody else can.
#   - an SSH key for GitHub Actions, generated here and printed once.
#   - known_hosts lines for this server, for the SSH_KNOWN_HOSTS secret.
#
# Safe to re-run: ownership and modes are reset each time, and a new key is
# made only when the user has none or --new-key is given.

set -euo pipefail

prog=${0##*/}
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root_dir=/var/www
web_group=www-data
site=""
user=""
ssh_host=""
ssh_port=22
new_key=0

usage() {
  cat <<EOF
Usage: sudo $prog <site> [options]

Create or repair the deploy user and directory for one site.

  <site>             site name, e.g. example.com

Options:
  --ssh-host HOST    host name or IP that GitHub connects to, i.e. the
                     SSH_HOST secret (default: <site>)
  --ssh-port PORT    SSH port, if not 22
  --user NAME        deploy user (default: deploy-<site>, dots as dashes)
  --root DIR         parent directory of sites (default: $root_dir)
  --new-key          replace the user's authorized keys with a new key
  -h, --help         show this help
EOF
}

die()  { echo "$prog: $*" >&2; exit 1; }
warn() { echo "$prog: warning: $*" >&2; }
say()  { printf '\n==> %s\n' "$*"; }
need() { [ $# -ge 2 ] && [ -n "$2" ] || die "$1 needs a value"; }

while [ $# -gt 0 ]; do
  case $1 in
    --ssh-host) need "$@"; ssh_host=$2; shift 2 ;;
    --ssh-port) need "$@"; ssh_port=$2; shift 2 ;;
    --user)     need "$@"; user=$2; shift 2 ;;
    --root)     need "$@"; root_dir=$2; shift 2 ;;
    --new-key)  new_key=1; shift ;;
    -h|--help)  usage; exit 0 ;;
    -*)         die "unknown option: $1 (see --help)" ;;
    *)          [ -z "$site" ] || die "unexpected argument: $1"; site=$1; shift ;;
  esac
done

[ -n "$site" ] || { usage >&2; exit 2; }
[[ $site =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || die "not a valid site name: $site"
user=${user:-deploy-${site//./-}}
[[ $user =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] ||
  die "not a valid user name (a-z, 0-9, _ and -, at most 32 characters): $user; pick one with --user"
[[ $ssh_port =~ ^[0-9]{1,5}$ ]] || die "not a valid port: $ssh_port"
ssh_host=${ssh_host:-$site}
root_dir=${root_dir%/}
[[ $root_dir == /?* ]] || die "--root must be an absolute path"
site_dir=$root_dir/$site

[ "$(id -u)" -eq 0 ] || die "run as root (sudo)"
[ -d "$root_dir" ] || die "$root_dir does not exist"
getent group "$web_group" >/dev/null || die "group $web_group not found; is Apache installed?"
# Commands below run as the deploy user, who may not be able to read the
# directory sudo started in (find fails when it can't return to it).
cd /

# --- deploy user --------------------------------------------------------------
say "Deploy user $user"
if id "$user" >/dev/null 2>&1; then
  echo "exists"
else
  # useradd leaves the password locked, so the account is key-only.
  useradd --create-home --shell /bin/bash --user-group "$user"
  echo "created"
fi
group=$(id -gn "$user")
home=$(getent passwd "$user" | cut -d: -f6)
[ "$group" != "$web_group" ] ||
  die "$user has $web_group as its primary group, which would let it read every site"
if grep -qx -- "$web_group" <<< "$(id -nG "$user" | tr ' ' '\n')"; then
  warn "$user is in group $web_group, so it can read other sites. Remove it: gpasswd -d $user $web_group"
fi
if grep -rqsw -- "$user" /etc/sudoers /etc/sudoers.d; then
  warn "$user is mentioned in sudoers; a site deploy user needs no sudo"
fi

# --- site directory -----------------------------------------------------------
say "Site directory $site_dir"
prev_owner=$(stat -c %U -- "$site_dir" 2>/dev/null || true)
install -d -o "$user" -g "$web_group" -m 2750 -- "$site_dir"
# -h: change a symlink itself, never what it points to.
chown -hR -- "$user:$web_group" "$site_dir"
# Modes are set as the deploy user (with group www-data, which the setgid bit
# needs), so a symlink swapped in mid-run can only lead to that user's files.
runuser -u "$user" -g "$group" -G "$web_group" -- \
  find "$site_dir" \( -type d -exec chmod 2750 {} + \) -o \( -type f -exec chmod 0640 {} + \)
if [ -n "$prev_owner" ] && [ "$prev_owner" != "$user" ]; then
  echo "owner changed from $prev_owner to $user"
fi
echo "owner $user, group $web_group, directories 2750, files 0640"

# --- SSH key ------------------------------------------------------------------
say "SSH key"
ssh_dir=$home/.ssh
private_key=""
if [ "$new_key" = 1 ] || [ ! -s "$ssh_dir/authorized_keys" ]; then
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  ssh-keygen -q -t ed25519 -N '' -C "github-actions deploy $site" -f "$tmp/key"
  private_key=$(cat "$tmp/key")
  # restrict: no forwarding and no terminal; running a command (rsync) works.
  # Written as the user, so a symlinked ~/.ssh can't redirect a root write.
  # $1 is expanded by the inner sh, so the single quotes are intended.
  # shellcheck disable=SC2016
  printf 'restrict %s\n' "$(cat "$tmp/key.pub")" |
    runuser -u "$user" -- sh -c \
      'umask 077 && mkdir -p "$1" && chmod 700 "$1" && cat > "$1/authorized_keys" && chmod 600 "$1/authorized_keys"' \
      sh "$ssh_dir"
  echo "new key authorized in $ssh_dir/authorized_keys (any previous keys removed)"
else
  echo "keeping the key in $ssh_dir/authorized_keys (--new-key replaces it)"
fi

# --- host keys ----------------------------------------------------------------
if [ "$ssh_port" = 22 ]; then
  host_pattern=$ssh_host
else
  host_pattern="[$ssh_host]:$ssh_port"
fi
known_hosts=""
for f in /etc/ssh/ssh_host_*_key.pub; do
  [ -r "$f" ] || continue
  read -r key_type key_data _ < "$f"
  known_hosts+="$host_pattern $key_type $key_data"$'\n'
done
[ -n "$known_hosts" ] || warn "no host keys found in /etc/ssh; run ssh-keyscan from your workstation instead"

# --- vhost conf ---------------------------------------------------------------
say "Vhost conf"
avail=/etc/apache2/sites-available/$site.conf
if [ -L "$avail" ]; then
  warn "$avail is a symlink to $(readlink -f -- "$avail"), which $user can edit. Replace it with a root-owned copy: sudo $script_dir/site-apply-conf.sh $site"
elif [ -e "$avail" ]; then
  echo "installed: $avail"
else
  echo "not installed yet. After the first deploy, run: sudo $script_dir/site-apply-conf.sh $site"
fi

# --- what to put in GitHub ----------------------------------------------------
say "GitHub: site repo > Settings > Environments > production > secrets"
echo "  SSH_HOST         $ssh_host"
echo "  SSH_USER         $user"
[ "$ssh_port" = 22 ] || echo "  SSH_PORT         $ssh_port"
if [ -n "$private_key" ]; then
  echo "  SSH_KEY          the private key below, BEGIN and END lines included."
  echo "                   It is not saved anywhere; if you lose it, run again with --new-key."
  echo
  printf '%s\n' "$private_key"
  echo
else
  echo "  SSH_KEY          unchanged"
fi
echo "  SSH_KNOWN_HOSTS  these lines:"
echo
printf '%s' "$known_hosts"

say "Caller workflow input"
echo "  deploy_path: $site_dir"
