#!/usr/bin/env bash
# Test against a new, local remote. Never contact the project remote.
set -euo pipefail
release=$PWD/.github/scripts/release.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE
export GIT_ALLOW_PROTOCOL=file GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
git init -q --bare -b main "$tmp/remote"
git init -q -b main "$tmp/work"
cd "$tmp/work"
git config user.email test@example.test
git config user.name Test
git config core.autocrlf false
git remote add origin ../remote
git commit -qm Original --allow-empty
old=$(git rev-parse HEAD)
git tag -a v1 -m Initial
git push -q origin main refs/tags/v1
tag=$(git ls-remote --exit-code --refs origin refs/tags/v1)
export OLD_V1=${tag%%[[:space:]]*}
[[ $OLD_V1 != "$old" ]]

mkdir -p .github/actions/deploy .github/workflows
touch .github/actions/deploy/action.yml .github/workflows/{check-site,deploy-rsync}.yml
echo 'version = "1.0.0"' > pyproject.toml
git add .
git commit -qm Rehearsal
passed=$(git rev-parse HEAD)
git commit -qm Candidate --allow-empty
candidate=$(git rev-parse HEAD)
git push -q origin main

mkdir dist bin
artifacts() {
  (cd dist && touch "iva2k_site_hosting-$1-py3-none-any.whl" "iva2k_site_hosting-$1.tar.gz" &&
    sha256sum "iva2k_site_hosting-$1-py3-none-any.whl" "iva2k_site_hosting-$1.tar.gz" > SHA256SUMS)
}
artifacts 1.0.0
# shellcheck disable=SC2016
printf '#!/bin/sh\ntest "$1 $2" = "release create" && test -f "$6" && test -f "$7" && test -f "$8"\n' > bin/gh
chmod +x bin/gh
export PATH="$PWD/bin:$PATH"
export GITHUB_SHA=$candidate GITHUB_REF=refs/heads/main GITHUB_EVENT_NAME=workflow_dispatch
export GITHUB_REPOSITORY=iva2k/site-hosting VERIFIED_SHA=$passed GITHUB_STEP_SUMMARY=$tmp/summary
remote() { git --git-dir=../remote "$@"; }
expect_failure() {
  local message=$1 expected=${2:-$OLD_V1}
  : > "$GITHUB_STEP_SUMMARY"
  if bash "$release" > "$tmp/log" 2>&1; then
    echo "Unexpected success for $message" >&2
    exit 1
  fi
  grep -Fq "$message" "$tmp/log" || { cat "$tmp/log" >&2; exit 1; }
  [[ $(remote rev-parse refs/tags/v1) == "$expected" ]]
  if grep -q 'Verified remote v1' "$GITHUB_STEP_SUMMARY"; then exit 1; fi
}

GITHUB_EVENT_NAME=pull_request expect_failure 'manual run'
GITHUB_EVENT_NAME=push expect_failure 'manual run'
GITHUB_REF=refs/heads/other expect_failure 'manual run'
GITHUB_REPOSITORY=example/fork expect_failure 'manual run'
VERIFIED_SHA=main expect_failure 'full commit SHA'
VERIFIED_SHA=$old expect_failure 'Repeat [#019]'
remote update-ref refs/heads/main "$passed"
expect_failure 'main moved'
remote update-ref refs/heads/main "$candidate"
remote update-ref refs/tags/v1 "$passed"
expect_failure 'v1 moved' "$passed"
remote update-ref refs/tags/v1 "$OLD_V1"

# A rejected atomic push must leave both tags alone.
hook=../remote/hooks/pre-receive
printf '#!/bin/sh\nexit 1\n' > "$hook"
chmod +x "$hook"
expect_failure 'Git rejected'
rm "$hook"

# A rollback after ls-remote but before the remote accepts the update must win.
hook=.git/hooks/pre-push
printf '#!/bin/sh\ngit --git-dir=../remote update-ref refs/tags/v1 %s\n' "$passed" > "$hook"
chmod +x "$hook"
expect_failure 'Git rejected' "$passed"
rm "$hook"
remote update-ref refs/tags/v1 "$OLD_V1"

# A different writer after the push must also leave Release red.
hook=../remote/hooks/post-receive
printf '#!/bin/sh\ngit update-ref refs/tags/v1 %s\n' "$passed" > "$hook"
chmod +x "$hook"
expect_failure 'does not point' "$passed"
rm "$hook"
remote update-ref refs/tags/v1 "$OLD_V1"
remote update-ref -d refs/tags/v1.0.0

# The recorded rehearsal cannot resolve in this unrelated, offline repository.
# The first release must stop, even with no explicit input.
VERIFIED_SHA='' expect_failure 'Cannot fetch the rehearsal commit'

: > "$GITHUB_STEP_SUMMARY"
bash "$release"
[[ $(remote rev-parse refs/tags/v1) == "$candidate" ]]
for sha in "$old" "$passed" "$candidate"; do grep -Fq "$sha" "$GITHUB_STEP_SUMMARY"; done
grep -Fq "Verified remote v1: $candidate" "$GITHUB_STEP_SUMMARY"

# Once v1 contains the composite actions, a new rehearsal is optional.
[[ $(remote rev-parse refs/tags/v1.0.0) == "$candidate" ]]
OLD_V1=$candidate
expect_failure 'already exists'
artifacts 1.0.1
echo 'version = "1.0.1"' > pyproject.toml
git commit -qam Followup
GITHUB_SHA=$(git rev-parse HEAD)
git push -q origin main
OLD_V1=$candidate VERIFIED_SHA='' bash "$release"
[[ $(remote rev-parse refs/tags/v1) == "$GITHUB_SHA" ]]
echo "Release checks passed"
