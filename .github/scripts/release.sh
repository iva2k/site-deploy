#!/usr/bin/env bash
# Only the Release job has a write token. Lint captured the object ID, which
# can differ from the commit ID for an annotated tag.
set -euo pipefail
fail() { echo "::error::$*" >&2; exit 1; }

[[ $GITHUB_EVENT_NAME == workflow_dispatch && $GITHUB_REF == refs/heads/main &&
   $GITHUB_REPOSITORY == iva2k/site-hosting ]] || fail "Releases require a manual run on main."
[[ $OLD_V1 =~ ^[0-9a-f]{40}$ && $GITHUB_SHA =~ ^[0-9a-f]{40}$ ]] || fail "Missing or invalid release SHA."
[[ $(git rev-parse HEAD) == "$GITHUB_SHA" ]] || fail "Checkout differs from the tested commit."
old_commit=$(git rev-parse --verify "$OLD_V1^{commit}") || fail "Cannot resolve the recorded v1 object."

# Require the cross-repository rehearsal when moving off the original inline
# workflows. Later releases can request the same comparison with verified_sha.
passed=${VERIFIED_SHA:-}
if [[ -z $passed ]] && ! git cat-file -e "$old_commit:.github/actions/deploy/action.yml" 2>/dev/null; then
  passed=20d28ad7ffb16016385cb1b8bc853aca61f9145b
fi
if [[ -n $passed ]]; then
  [[ $passed =~ ^[0-9a-f]{40}$ ]] || fail "verified_sha must be a full commit SHA."
  # A tested branch may have been squash-merged or deleted.
  if ! git cat-file -e "$passed^{commit}" 2>/dev/null; then
    git fetch --no-tags origin "$passed" ||
      fail "Cannot fetch the rehearsal commit $passed. Repeat [#019] and provide verified_sha."
  fi
  [[ $(git cat-file -t "$passed") == commit ]] || fail "verified_sha must identify a commit."
  git diff --quiet "$passed" "$GITHUB_SHA" -- .github/workflows/deploy-rsync.yml \
    .github/workflows/check-site.yml .github/actions/ ||
    fail "Workflows or actions differ from $passed. Repeat [#019] and supply the tested verified_sha."
fi

tag=refs/tags/v1
{
  echo '## Release v1'
  echo
  echo "- Previous commit: $old_commit"
  echo "- Tested commit: $GITHUB_SHA"
  if [[ -n $passed ]]; then echo "- site-hosting commit tested by the dummy site: $passed"; fi
} >> "$GITHUB_STEP_SUMMARY"

# Refuse stale runs even if Git would consider the push already up to date.
refs=$(git ls-remote --refs origin refs/heads/main "$tag")
grep -Fxq "$OLD_V1"$'\t'"$tag" <<< "$refs" || fail "v1 moved during the run. Review it before retrying."
grep -Fxq "$GITHUB_SHA"$'\trefs/heads/main' <<< "$refs" || fail "main moved during the run. Test the new head."
if ! git push --force-with-lease="$tag:$OLD_V1" origin "$GITHUB_SHA:$tag"; then
  cat >&2 <<EOF
::error::Git rejected the release push. Check permissions and the current refs.
If the workflow token lacks permission, run these commands from a trusted checkout:
git fetch --no-tags origin main &&
test "\$(git ls-remote --exit-code --refs origin refs/heads/main | cut -f1)" = "$GITHUB_SHA" &&
git push --force-with-lease=$tag:$OLD_V1 origin $GITHUB_SHA:$tag &&
test "\$(git ls-remote --exit-code --refs origin $tag | cut -f1)" = "$GITHUB_SHA"
EOF
  exit 1
fi
actual=$(git ls-remote --exit-code --refs origin "$tag")
[[ $actual == "$GITHUB_SHA"$'\t'"$tag" ]] || fail "Remote v1 does not point to the tested commit."
echo "- Verified remote v1: $GITHUB_SHA" >> "$GITHUB_STEP_SUMMARY"
