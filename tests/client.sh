#!/usr/bin/env bash
# Run only in the disposable client. The deploy scripts write ~/.ssh.
set -euo pipefail
trap 'echo "Client check failed at line $LINENO" >&2' ERR
if [[ $1 == remote ]]; then
  cat >> ~/.ssh/config <<'EOF'
Host workstation-test
  User testoperator
  HostName server
  IdentityFile /credentials/testoperator
  UserKnownHostsFile /credentials/known_hosts
  StrictHostKeyChecking yes
EOF
  bin/site-hosting check --only cert,names,headers --server workstation-test --config tests/sites.yaml --json > /tmp/remote
  jq -e 'length == 5 and all(.[]; .code==0)' /tmp/remote
  rc=0
  bin/site-hosting apply-conf --server workstation-test --config tests/sites.yaml --json > /tmp/remote || rc=$?
  [[ $rc == 2 ]]
  jq -e '.code==2' /tmp/remote
  exit 0
fi
deploy=/repo/.github/actions/deploy
check=/repo/.github/actions/check-site
export DEPLOY_PATH=/var/www/example.test SOURCE_DIR=. VHOST_CONF=example.test.conf
export SSH_HOST=server SSH_USER=deploy-example-test
SSH_KEY=$(cat /credentials/key)
SSH_KNOWN_HOSTS=$(cat /credentials/known_hosts)
export SSH_KEY SSH_KNOWN_HOSTS
export GITHUB_OUTPUT=/tmp/outputs GITHUB_STEP_SUMMARY=/tmp/summary
export EXTRA_EXCLUDE=excluded STAMP_FILE=DEPLOY.json
export GITHUB_SERVER_URL=https://example.test GITHUB_REPOSITORY=test/site GITHUB_RUN_ID=1 GITHUB_REF_NAME=main
export PATH=/repo/tests/bin:$PATH DELAYS=/tmp/delays

# Keep expected Actions annotations out of the runner's log.
expect() {
  local wanted=$1 rc=0
  shift
  : > "$GITHUB_STEP_SUMMARY"
  : > "$DELAYS"
  "$@" > /tmp/log 2>&1 || rc=$?
  if [[ $rc != "$wanted" ]]; then
    sed 's/^/  /' /tmp/log >&2
    echo "Expected status $wanted for $*, got $rc" >&2
    exit 1
  fi
}

closed() {
  if ssh -O check deploy-target 2>/dev/null; then
    echo "SSH master still running" >&2
    exit 1
  fi
}

if [[ $1 == first ]]; then
  cat /etc/os-release
  curl --version
  python3 examples/starter/new-site.py /site --domain example.test
  cd /site
  git init -q -b main
  git config user.name Test
  git config user.email test@example.test
  touch html/obsolete excluded
  git add .
  git commit -qm Initial
  DEPLOY_PATH=/var/../bad expect 1 bash "$deploy/validate.sh"
  grep -Fq '::error::deploy_path must not contain' /tmp/log
  SOURCE_DIR=./web/ expect 0 bash "$deploy/validate.sh"
  grep -Fxq sparse=web "$GITHUB_OUTPUT"
  URL=http://example.test/ FILE=html/index.html expect 1 bash "$check/validate.sh"
  URL=https://example.test/ FILE=../index.html expect 1 bash "$check/validate.sh"
  SSH_KEY='' expect 1 bash "$deploy/configure.sh"
  grep -Fq '::error::Missing secrets: SSH_KEY' /tmp/log
else
  cd /site
  git rm -q html/obsolete
  git commit -qm Delete
fi

GITHUB_SHA=$(git rev-parse HEAD)
export GITHUB_SHA
bash "$deploy/validate.sh"
grep -Fxq sparse= "$GITHUB_OUTPUT"
grep -Fxq "path=$DEPLOY_PATH" "$GITHUB_OUTPUT"
bash "$deploy/configure.sh"
expect 0 bash "$deploy/deploy.sh"
closed
jq -e --arg sha "$GITHUB_SHA" '.sha == $sha' DEPLOY.json
if [[ $1 == first ]]; then
  grep -Fq '::warning title=Vhost conf not applied::' /tmp/log
  grep -Fq 'sudo site-apply-conf.sh example.test' "$GITHUB_STEP_SUMMARY"
  echo "First deploy warned about the missing conf"
  exit 0
fi
grep -Fq 'matches the deployed example.test.conf' /tmp/log
if grep -Fq '::warning' /tmp/log; then exit 1; fi
test ! -s "$GITHUB_STEP_SUMMARY"
echo "Second deploy found the installed conf"

# The matching conf must never turn an upload error into success.
PATH="/repo/tests/fail:$PATH" expect 23 bash "$deploy/deploy.sh"
grep -Fq 'Master running' /tmp/log
closed
echo "Failed rsync closed the master"

DEPLOY_PATH=/var/www/example.test-other expect 12 bash "$deploy/deploy.sh"
grep -Fq 'site-deploy-gate: refused: upload outside /var/www/example.test' /tmp/log
closed
echo "Gate refused the sibling path"

# No listener on this port. Only transient failures get three attempts.
SSH_PORT=2222 bash "$deploy/configure.sh"
expect 1 bash "$deploy/deploy.sh"
grep -Fq '::error::Could not open an SSH connection to the server in 3 attempts.' /tmp/log
test "$(grep -c '^::warning::SSH connection attempt' /tmp/log)" = 2
test "$(cat "$DELAYS")" = $'10\n10'
closed

ssh-keygen -q -t ed25519 -N '' -f /tmp/wrong
for reason in 'Permission denied' 'Host key verification failed'; do
  if [[ $reason == 'Permission denied' ]]; then
    SSH_KEY=$(cat /tmp/wrong) bash "$deploy/configure.sh"
  else
    SSH_KNOWN_HOSTS="server $(cat /tmp/wrong.pub)" bash "$deploy/configure.sh"
  fi
  expect 1 bash "$deploy/deploy.sh"
  grep -Fq "$reason" /tmp/log
  grep -Fq '::error::The server refused the login, or its host key' /tmp/log
  test ! -s "$DELAYS"
  closed
  echo "$reason stopped without retry"
done

python3 /repo/tests/check.py
