#!/usr/bin/env bash
set -eo pipefail

# A single shell owns the master connection, including on a failed rsync.
trap 'ssh -O exit deploy-target 2>/dev/null || true' EXIT
debug_ssh() {
  [ -n "$SSH_DEBUG" ] || return 0
  echo "=== known_hosts fingerprints ==="
  ssh-keygen -lf ~/.ssh/known_hosts || echo "(empty or invalid)"
  echo "=== live server fingerprints ==="
  ssh-keyscan -T 10 -p "${SSH_PORT:-22}" "$SSH_HOST" 2>/dev/null | ssh-keygen -lf - ||
    echo "(scan failed)"
  echo "=== last connection attempt ==="
  tail -n 60 ~/.ssh/connect.log || true
  echo "=== shared connection ==="
  ssh -O check deploy-target || true
}

# Retry network drops, but stop on authentication errors.
log=~/.ssh/connect.log
verbose=()
if [ -n "$SSH_DEBUG" ]; then verbose=(-vv); fi
for attempt in 1 2 3; do
  rm -f "$log"
  if ssh "${verbose[@]}" -E "$log" -fN deploy-target; then break; fi
  [ -n "$SSH_DEBUG" ] || cat "$log"
  if grep -qE 'Permission denied|Host key verification failed' "$log"; then
    echo "::error::The server refused the login, or its host key isn't the one in SSH_KNOWN_HOSTS. See 'Troubleshooting' in site-hosting's docs/server-setup.md."
    debug_ssh
    exit 1
  fi
  if [ "$attempt" -lt 3 ]; then
    echo "::warning::SSH connection attempt $attempt failed; retrying in 10s"
    sleep 10
  fi
done
# Stop here if no attempt got through, so that later steps don't each
# wait for a timeout of their own.
if ! ssh -O check deploy-target 2>/dev/null; then
  echo "::error::Could not open an SSH connection to the server in 3 attempts. See 'Connection timed out' in site-hosting's docs/server-setup.md."
  debug_ssh
  exit 1
fi
debug_ssh

if [ -n "$STAMP_FILE" ]; then
  jq -nc \
    --arg sha "$GITHUB_SHA" \
    --arg ref "$GITHUB_REF_NAME" \
    --arg time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --arg run_url "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID" \
    --arg repository "$GITHUB_REPOSITORY" \
    '{sha: $sha, ref: $ref, time: $time, run_url: $run_url, repository: $repository}' \
    > "${SOURCE_DIR%/}/$STAMP_FILE"
fi

[ -d "$SOURCE_DIR" ] || { echo "::error::source '$SOURCE_DIR' is not a directory"; exit 1; }
excludes=(--exclude=.git --exclude=.github --exclude=.DS_Store --exclude=Thumbs.db)
while read -r pattern; do
  [ -z "$pattern" ] || excludes+=("--exclude=$pattern")
done <<< "$EXTRA_EXCLUDE"

# -rlt rather than -a: the runner's owner, group and modes mean
# nothing on the server. New files get the modes below and group
# www-data from the setgid site directory. Without -p, rsync never
# chmods a new directory, which would clear its inherited setgid bit
# (the deploy user is not in www-data). Files already on the server
# keep their modes; site-setup.sh resets them.
rsync -rltz --delete --omit-dir-times --itemize-changes \
  --chmod=D750,F640 \
  "${excludes[@]}" \
  "${SOURCE_DIR%/}/" "deploy-target:$DEPLOY_PATH/"

if [ -n "$VHOST_CONF" ]; then
  name=${VHOST_CONF##*/}
  site=${name%.conf}
  deployed=$DEPLOY_PATH/${VHOST_CONF#./}
  installed=/etc/apache2/sites-available/$name
  rc=0
  # Paths are quoted here (%q) on purpose, for the remote shell.
  # shellcheck disable=SC2029
  ssh deploy-target "cmp -s -- $(printf '%q' "$deployed") $(printf '%q' "$installed")" || rc=$?
  case $rc in
    0)
      echo "$installed matches the deployed $VHOST_CONF."
      ;;
    255)
      echo "::error::SSH failed while comparing the vhost conf."
      exit 1
      ;;
    *)
      cmd="sudo site-apply-conf.sh $site"
      [ "$deployed" = "/var/www/$site/$name" ] || cmd="$cmd --conf $deployed"
      msg="$VHOST_CONF isn't installed yet, or differs from the copy Apache uses. To apply it, run on the server: $cmd"
      echo "::warning title=Vhost conf not applied::$msg"
      printf '### Vhost conf not applied\n\n%s\n' "$msg" >> "$GITHUB_STEP_SUMMARY"
      ;;
  esac
fi
