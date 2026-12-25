#!/usr/bin/env bash
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# Temporary exception until actionlint understands self-references (issue 711).
lint() {
  # Git Bash translates /repo to a Windows path unless conversion is disabled.
  # Run as the caller so actionlint can traverse the private mktemp directory.
  MSYS_NO_PATHCONV=1 docker run --rm --user "$(id -u):$(id -g)" \
    -v "$(pwd -W 2>/dev/null || pwd):/repo:ro" -w /repo rhysd/actionlint:1.7.12 \
    -ignore 'specifying action "\$/' "$@"
}

lint .github/workflows/*.yml
python3 examples/starter/new-site.py "$tmp/a" --domain example.com --alias example.net --name "Example Co"
python3 examples/starter/new-site.py "$tmp/b" --domain example.org --canonical apex --site-root web
cd "$tmp"
if grep -rnP '(?<!\$)\{\{' a b --exclude=AGENTS.md; then exit 1; fi
for layout in a b; do
  workflows=$layout/.github/workflows
  grep -Fq 'iva2k/site-hosting/.github/workflows/deploy-rsync.yml@v1' "$workflows/deploy.yml"
  grep -Fq 'iva2k/site-hosting/.github/workflows/check-site.yml@v1' "$workflows/check-site.yml"
  lint "$workflows"/*.yml
  sed -i '/^  # workflow_run:/,/^  #   branches:/s/^  # /  /' "$workflows/check-site.yml"
  grep -qx '  workflow_run:' "$workflows/check-site.yml"
  lint "$workflows"/*.yml
done
