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
#   - an SSH key for GitHub Actions, generated here and printed once, with
#     site-deploy-gate.sh as its forced command: the key can upload into
#     /var/www/<site> and run the workflow's vhost check, nothing else.
#   - known_hosts lines for this server, for the SSH_KNOWN_HOSTS secret.
#
# Safe to re-run: ownership and modes are reset each time, a new key is made
# only when the user has none or --new-key is given, and a key without the
# gate gets it.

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
key_file=""
only=0
no_gate=0
no_vhost=0
gate=$script_dir/site-deploy-gate.sh
rrsync=/usr/bin/rrsync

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
  --public-key FILE  add one ed25519 public key (- for stdin)
  --only-key FILE    keep only this already authorized ed25519 key
  --no-gate          leave the key without site-deploy-gate.sh, which limits
                     it to uploading into the site directory: a new key gets
                     'restrict' alone, an existing one is left as it is
  --no-vhost         the tree is not a site of its own (an app's code, pages
                     another site's vhost serves): skip the vhost conf step
  -h, --help         show this help
EOF
}

die()  { echo "$prog: $*" >&2; exit 1; }
warn() { echo "$prog: warning: $*" >&2; }
say()  { printf '\n==> %s\n' "$*"; }
need() { if [ $# -lt 2 ] || [ -z "$2" ]; then die "$1 needs a value"; fi; }

while [ $# -gt 0 ]; do
  case $1 in
    --ssh-host) need "$@"; ssh_host=$2; shift 2 ;;
    --ssh-port) need "$@"; ssh_port=$2; shift 2 ;;
    --user)     need "$@"; user=$2; shift 2 ;;
    --root)     need "$@"; root_dir=$2; shift 2 ;;
    --new-key)  new_key=1; shift ;;
    --public-key|--only-key)
      need "$@"
      [ -z "$key_file" ] || die "give only one key option"
      if [ "$1" = --only-key ]; then only=1; fi
      key_file=$2; shift 2 ;;
    --no-gate)  no_gate=1; shift ;;
    --no-vhost) no_vhost=1; shift ;;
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
if [ "$no_gate" = 1 ]; then
  key_opts=restrict
else
  # The gate runs for every login with the key, so only root may change it. Its
  # path and the site directory go into authorized_keys and through the deploy
  # user's shell, so they must be plain.
  [ -x "$gate" ] || die "$gate not found or not executable (or use --no-gate)"
  read -r gate_owner gate_mode < <(stat -c '%U %a' -- "$gate")
  if [ "$gate_owner" != root ] || (( (8#$gate_mode & 8#022) != 0 )); then
    die "$gate must be owned by root and writable only by root"
  fi
  [[ $gate =~ ^[A-Za-z0-9/._-]+$ ]] ||
    die "can't name '$gate' in a key: only letters, digits and . _ - / (or use --no-gate)"
  # The same test the gate applies to its argument and to every path it is sent.
  [[ $site_dir =~ ^(/[A-Za-z0-9._-]+)+$ && /$site_dir/ != */./* && /$site_dir/ != */../* ]] ||
    die "the gate can't confine a key to '$site_dir': give --root as a plain path, with letters, digits and . _ -, and no //, . or .. (or use --no-gate)"
  key_opts="restrict,command=\"$gate $site_dir\""
fi
# Validate before changing anything, including creating a user.
if [ -n "$key_file" ]; then
  [ "$new_key$no_gate" = 00 ] || die "external keys require the gate and exclude --new-key"
  if [ "$key_file" = - ]; then key_file=/dev/stdin; fi
  mapfile -t lines < "$key_file"
  [ "${#lines[@]}" = 1 ] || die "expected one public key"
  read -r kind blob _ <<< "${lines[0]}"
  if [[ $kind != ssh-ed25519 || ! $blob =~ ^[A-Za-z0-9+/]{68}$ ]] ||
     ! ssh-keygen -lf - <<< "$kind $blob" >/dev/null; then
    die "expected an ed25519 public key"
  fi
  entry="$key_opts $kind $blob"
  keys=""
  if id "$user" >/dev/null 2>&1; then
    auth=$(getent passwd "$user" | cut -d: -f6)/.ssh/authorized_keys
    if [ -e "$auth" ]; then
      keys=$(runuser -u "$user" -- cat -- "$auth") || die "cannot read authorized keys"
    fi
  fi
  found=0
  while IFS= read -r line; do
    if [[ $line == "$entry" || $line == "$entry "* ]]; then found=1; fi
  done <<< "$keys"
  [ "$only" = 0 ] || [ "$found" = 1 ] || die "key is not authorized with this gate"
fi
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
# A home at or under the site directory would put ~/.ssh and the shell's
# dotfiles in reach of every upload, past the gate. useradd never does this;
# an existing account (--user) might.
real_home=$(realpath -m -- "$home")
real_site=$(realpath -m -- "$site_dir")
if [ "$real_home" = "$real_site" ] || [[ $real_home == "$real_site"/* ]]; then
  die "$user's home $home is $site_dir or inside it, so a deploy could rewrite its ~/.ssh; pick another --user"
fi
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

# Replace authorized_keys with stdin. Written as the user, so a symlinked
# ~/.ssh can't redirect a root write, and renamed into place, so sshd never
# reads half a file. $1 is expanded by the inner sh, so the single quotes are
# intended.
write_keys() {
  # shellcheck disable=SC2016
  runuser -u "$user" -- sh -c \
    'umask 077 && mkdir -p "$1" && chmod 700 "$1" && cat > "$1/authorized_keys.new" &&
     chmod 600 "$1/authorized_keys.new" && mv -f "$1/authorized_keys.new" "$1/authorized_keys"' \
    sh "$ssh_dir"
}

if [ -n "$key_file" ]; then
  if [ "$only" = 1 ]; then
    if [ "$keys" != "$entry" ]; then printf '%s\n' "$entry" | write_keys; fi
  elif [ "$found" = 0 ]; then
    printf '%s%s\n' "${keys:+$keys$'\n'}" "$entry" | write_keys
  fi
  echo "public key authorized"
elif [ "$new_key" = 1 ] || [ ! -s "$ssh_dir/authorized_keys" ]; then
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  ssh-keygen -q -t ed25519 -N '' -C "github-actions deploy $site" -f "$tmp/key"
  private_key=$(cat "$tmp/key")
  # restrict: no forwarding and no terminal. command=: the gate decides what runs.
  printf '%s %s\n' "$key_opts" "$(cat "$tmp/key.pub")" | write_keys
  echo "new key authorized in $ssh_dir/authorized_keys (any previous keys removed)"
elif [ "$no_gate" = 1 ]; then
  echo "keeping the key in $ssh_dir/authorized_keys (--new-key replaces it); --no-gate: left as it is"
else
  echo "keeping the key in $ssh_dir/authorized_keys (--new-key replaces it)"
  # Put the gate on keys this script wrote before it had one ('restrict' alone),
  # and on keys whose gate names another path. Other lines stay as they are.
  keys=$(runuser -u "$user" -- cat -- "$ssh_dir/authorized_keys") ||
    die "cannot read $ssh_dir/authorized_keys as $user"
  out="" gated=0 other=0
  while IFS= read -r line; do
    case $line in
      ''|'#'*|"$key_opts "*) ;;
      'restrict '*)
        line="$key_opts ${line#restrict }"; gated=$((gated + 1)) ;;
      'restrict,command="'*'/site-deploy-gate.sh '*'" '*)
        line="$key_opts ${line#*\" }"; gated=$((gated + 1)) ;;
      *)
        other=$((other + 1)) ;;
    esac
    out+=$line$'\n'
  done <<< "$keys"
  if [ "$gated" -gt 0 ]; then
    printf '%s' "$out" | write_keys
    echo "gate put on $gated key(s); the keys themselves are unchanged"
  else
    echo "gate already in place"
  fi
  [ "$other" = 0 ] ||
    warn "$other line(s) in $ssh_dir/authorized_keys have options this script doesn't write, so they were left as they are. A key there without the gate can run any command as $user"
fi
if [ "$no_gate" = 0 ]; then
  echo "gate: the key can upload into $site_dir and run the vhost check, nothing else"
  [ -x "$rrsync" ] ||
    warn "$rrsync not found, so the gate refuses every upload: install rsync 3.2.4 or newer, which ships it"
  command -v python3 >/dev/null ||
    warn "python3 not found, which $rrsync needs: install python3"
elif [ -n "$private_key" ]; then
  echo "no gate (--no-gate): this key can run any command as $user"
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
if [ "$no_vhost" = 1 ]; then
  echo "skipped (--no-vhost): this tree isn't a site of its own, so it has no conf to install"
elif [ -L "$avail" ]; then
  warn "$avail is a symlink to $(readlink -f -- "$avail"), which $user can edit. Replace it with a root-owned copy: sudo $script_dir/site-apply-conf.sh $site"
elif [ -e "$avail" ]; then
  echo "installed: $avail"
else
  echo "not installed yet. After the first deploy, run: sudo $script_dir/site-apply-conf.sh $site"
fi

# --- what to put in GitHub ----------------------------------------------------
if [ "$no_vhost" = 1 ]; then
  say "GitHub: site repo > Settings > Environments > <this tree's own environment> > secrets"
else
  say "GitHub: site repo > Settings > Environments > production > secrets"
fi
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
if [ "$no_vhost" = 1 ]; then
  echo "  vhost_conf:  leave it out"
  echo "  environment: the environment that holds the secrets above"
fi
