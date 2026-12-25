#!/usr/bin/env bash
# Only in the disposable server, after the deploy tests.
set -euo pipefail
export SSL_CERT_FILE=/credentials/ca.pem
PYTHONPATH=src python3 tests/server_ref.py
cli=bin/site-hosting
conf=/var/www/example.test/example.test.conf
installed=/etc/apache2/sites-available/example.test.conf
config=tests/sites.yaml
"$cli" apache test --config "$config"
"$cli" check --config "$config"
expect_diff() {
  local code=0
  "$cli" check "$@" --json >/tmp/report || code=$?
  [[ $code == 1 ]]
  jq -e 'any(.[]; .code==1)' /tmp/report
}
echo '# differs' >> "$conf"
expect_diff --only vhost --config "$config"
cp "$installed" "$conf"
cp "$config" /tmp/missing
printf '  - name: missing.invalid\n    alias_of: example.test\n' >> /tmp/missing
expect_diff --config /tmp/missing --only names
sed 's/name: Example,/canonical: apex, name: Example,/' "$config" >/tmp/wrong
expect_diff --config /tmp/wrong --only names
sed -i '/Include /a\    Header always unset Referrer-Policy' "$installed"
apache2ctl configtest && apache2ctl graceful
sleep 1
expect_diff --config "$config" --only headers
cp "$conf" "$installed"
apache2ctl configtest && apache2ctl graceful
code=0
runuser -u nobody -- "$cli" check --config "$config" --only vhost --json >/tmp/report || code=$?
[[ $code == 2 ]]
grep -q skipped /tmp/report

# A second site keeps the runner's own key untouched.
setup=scripts/site-setup.sh
keys=/home/deploy-rotate-test/.ssh/authorized_keys
for k in old new; do ssh-keygen -q -t ed25519 -N '' -f /tmp/"$k"; done
for bad in /tmp/new /dev/null; do
  if "$setup" rotate.test --public-key "$bad"; then exit 1; fi
  test ! -e /var/www/rotate.test
done
"$setup" rotate.test --public-key /tmp/old.pub >/dev/null
cp "$keys" /tmp/original-keys
if "$setup" rotate.test --only-key /tmp/new.pub; then exit 1; fi
if cat /tmp/{old,new}.pub | "$setup" rotate.test --public-key -; then exit 1; fi
if printf 'restrict %s\n' "$(cat /tmp/new.pub)" | "$setup" rotate.test --public-key -; then exit 1; fi
cmp "$keys" /tmp/original-keys
"$setup" rotate.test --public-key - </tmp/new.pub >/dev/null
"$setup" rotate.test --public-key /tmp/new.pub >/dev/null
[[ $(wc -l < "$keys") == 2 ]]
upload() {
  rsync -e "ssh -o BatchMode=yes -i /tmp/$1 -o UserKnownHostsFile=/credentials/known_hosts -o StrictHostKeyChecking=yes" \
    tests/sites.yaml deploy-rotate-test@server:/var/www/rotate.test/
}
upload old
upload new
"$setup" rotate.test --only-key /tmp/new.pub >/dev/null
if upload old 2>/dev/null; then exit 1; fi
upload new
PYTHONPATH=src python3 tests/launch.py
