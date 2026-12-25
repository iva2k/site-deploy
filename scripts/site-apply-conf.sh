#!/usr/bin/env bash
#
# Install a site's deployed vhost conf into Apache, once you've seen it. Run as
# root after a deploy that changed the conf:
#
#   sudo site-apply-conf.sh example.com
#
# The site's deploy user can write /var/www/<site>/<site>.conf, and anyone who
# can edit a vhost conf can run commands as root (piped logs, for one). So
# Apache never reads that file. This script shows the diff against the
# installed copy, asks, installs a root-owned copy in sites-available, enables
# the site and reloads Apache. If configtest fails, the previous conf is put
# back and Apache is left alone.

set -euo pipefail

prog=${0##*/}
root_dir=/var/www
avail_dir=/etc/apache2/sites-available
enabled_dir=/etc/apache2/sites-enabled
site=""
conf=""
assume_yes=0
shared=0
common=/etc/apache2/site-hosting/static-site.conf
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

usage() {
  cat <<EOF
Usage: sudo $prog <site> [options]

Review and install the vhost conf deployed with a site.

  <site>          site name, e.g. example.com; installed as $avail_dir/<site>.conf

Options:
  --shared        review and install the shared static-site.conf alone
  --conf PATH     deployed conf to install (default: <root>/<site>/<site>.conf).
                  It is read as the site's deploy user.
  --root DIR      parent directory of sites (default: $root_dir)
  --yes           install without asking (the diff is still shown)
  -h, --help      show this help
EOF
}

die()  { echo "$prog: $*" >&2; exit 1; }
warn() { echo "$prog: warning: $*" >&2; }
say()  { printf '\n==> %s\n' "$*"; }
need() { if [ $# -lt 2 ] || [ -z "$2" ]; then die "$1 needs a value"; fi; }

while [ $# -gt 0 ]; do
  case $1 in
    --shared) shared=1; shift ;;
    --conf)    need "$@"; conf=$2; shift 2 ;;
    --root)    need "$@"; root_dir=$2; shift 2 ;;
    --yes)     assume_yes=1; shift ;;
    -h|--help) usage; exit 0 ;;
    -*)        die "unknown option: $1 (see --help)" ;;
    *)         [ -z "$site" ] || die "unexpected argument: $1"; site=$1; shift ;;
  esac
done

if [ "$shared" = 1 ]; then
  [ -z "$site$conf" ] || die "--shared takes no site or --conf"
  site=static-site
fi
[ -n "$site" ] || { usage >&2; exit 2; }
[[ $site =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || die "not a valid site name: $site"
root_dir=${root_dir%/}
[[ $root_dir == /?* ]] || die "--root must be an absolute path"
site_dir=$root_dir/$site
src=${conf:-$site_dir/$site.conf}
dst=$avail_dir/$site.conf

[ "$(id -u)" -eq 0 ] || die "run as root (sudo)"
if [ "$shared" = 1 ]; then
  src=$script_dir/../apache/static-site.conf
  dst=$common
  owner=root
else
  [ -d "$site_dir" ] || die "$site_dir not found"
  owner=$(stat -c %U -- "$site_dir")
fi
cd /  # some commands below run as $owner, who may not be able to read the cwd

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# Read as the site's owner, not as root: if the path is a symlink, it can only
# reach what that user could read anyway. Everything below uses this snapshot,
# so a deploy landing mid-review can't swap what gets installed.
runuser -u "$owner" -- cat -- "$src" > "$tmp/new" 2>/dev/null ||
  die "cannot read $src as $owner. Has the site been deployed?"

if [ -L "$dst" ]; then
  say "$dst is a symlink to $(readlink -f -- "$dst"); it will become a root-owned copy"
  old=/dev/null
elif [ -e "$dst" ]; then
  old=$dst
else
  say "$dst is not installed yet"
  old=/dev/null
fi

if [ "$shared" = 0 ] && grep -Eq '^[[:space:]]*Include /etc/apache2/site-hosting/static-site\.conf$' "$tmp/new" &&
   [ ! -f "$common" ]; then
  die "install the shared settings first: sudo $script_dir/site-apply-conf.sh --shared"
fi
enabled=$shared
if [ -e "$enabled_dir/$site.conf" ]; then enabled=1; fi
if [ "$old" != /dev/null ] && [ "$enabled" = 1 ] && cmp -s -- "$old" "$tmp/new"; then
  say "$dst is up to date and enabled; nothing to do"
  exit 0
fi

if [ "$old" = /dev/null ]; then
  say "Conf to install, from $src"
  cat -- "$tmp/new"
else
  say "Changes, installed -> deployed"
  diff -u --label "$dst" --label "$src" -- "$old" "$tmp/new" || true
fi

# Not a security check, only a prompt to look closely: directives that act
# outside this site's directory or run programs.
flag='^[[:space:]]*((LoadModule|LoadFile|Include|IncludeOptional|User|Group|ServerRoot|PidFile|Mutex|RewriteMap|ScriptAlias|ScriptAliasMatch|Action|ProxyPass|ProxyPassMatch|Define|PassEnv|SetEnv[[:space:]]+LD_[A-Z_]*)[[:space:]]|(CustomLog|ErrorLog|TransferLog|GlobalLog)[[:space:]]+"?[|])'
echo
if grep -nEi -- "$flag" "$tmp/new" | grep -Ev '^[0-9]+:[[:space:]]*Include /etc/apache2/site-hosting/static-site\.conf$' > "$tmp/flagged"; then
  warn "look closely at these lines, which can reach beyond the site:"
  sed 's/^/    /' "$tmp/flagged" >&2
fi
echo "Check that the file paths in it stay inside $site_dir, or are ones you expect."

if [ "$assume_yes" != 1 ]; then
  [ -t 0 ] || die "stdin is not a terminal; add --yes to install without asking"
  read -r -p "Install as $dst and reload Apache? [y/N] " answer
  case $answer in
    [yY]|[yY][eE][sS]) ;;
    *) die "nothing changed" ;;
  esac
fi

if [ "$shared" = 1 ]; then install -d -m 0755 /etc/apache2/site-hosting; fi
had_old=0
if [ -e "$dst" ] || [ -L "$dst" ]; then
  cp -P -- "$dst" "$tmp/old"
  had_old=1
fi
rm -f -- "$dst"
install -o root -g root -m 0644 -- "$tmp/new" "$dst"
newly_enabled=0
if [ "$shared" = 0 ] && [ ! -e "$enabled_dir/$site.conf" ]; then
  a2ensite -q "$site"
  newly_enabled=1
fi

if ! apache2ctl configtest; then
  rm -f -- "$dst"
  if [ "$had_old" = 1 ]; then cp -P -- "$tmp/old" "$dst"; fi
  if [ "$newly_enabled" = 1 ]; then a2dissite -q "$site"; fi
  die "configtest failed. The previous conf is back in place and Apache was not reloaded."
fi
systemctl reload apache2
say "Installed $dst and reloaded Apache"
