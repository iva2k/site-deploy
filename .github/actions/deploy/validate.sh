#!/usr/bin/env bash
set -eo pipefail

fail() { echo "::error::$*"; exit 1; }
path=${DEPLOY_PATH%/}
[[ $path =~ ^(/[A-Za-z0-9._-]+){2,}$ ]] ||
  fail "deploy_path must be an absolute path at least two levels deep, such as /var/www/example.com (got '$DEPLOY_PATH')"
[[ /$path/ != */./* && /$path/ != */../* ]] ||
  fail "deploy_path must not contain . or .. segments"
for rel in "$SOURCE_DIR" "$VHOST_CONF" "$STAMP_FILE"; do
  [[ $rel != *$'\n'* && $rel != *$'\r'* && $rel != /* && /$rel/ != */../* ]] ||
    fail "'$rel' must be a relative path without .. (source is relative to the repository; vhost_conf and stamp_file to source)"
done
echo "path=$path" >> "$GITHUB_OUTPUT"
# Sparse checkout pattern for a subdirectory source; empty for the
# whole repository.
src=${SOURCE_DIR#./}
src=${src%/}
if [ "$src" = . ]; then src=; fi
echo "sparse=$src" >> "$GITHUB_OUTPUT"
