#!/usr/bin/env bash
# Run after the second deploy in the disposable server.
set -euo pipefail
shared=/etc/apache2/site-hosting/static-site.conf
src=apache/static-site.conf
cmp "$src" "$shared"
page() {
  curl -sS --noproxy '*' -H "Host: $1" -H 'Accept-Encoding: gzip' -D - -o /dev/null "http://127.0.0.1:880/$2"
}
for target in 'www.example.test / 200' 'example.test / 301' 'www.example.test /missing 404'; do
  read -r name path code <<< "$target"
  headers=$(page "$name" "${path#/}")
  grep -Fq " $code " <<< "$headers"
  grep -iq 'Strict-Transport-Security: max-age=86400' <<< "$headers"
done
page www.example.test '' > /tmp/headers
grep -iq 'Cache-Control: no-cache' /tmp/headers
grep -iq 'Content-Encoding: gzip' /tmp/headers
page www.example.test assets/favicon.svg > /tmp/headers
grep -iq 'max-age=604800' /tmp/headers
printf '\nInvalidDirective\n' >> "$src"
if scripts/site-apply-conf.sh --shared --yes >/dev/null 2>&1; then exit 1; fi
grep -q InvalidDirective "$shared" && exit 1
cp "$shared" "$src"
conf=/etc/apache2/sites-available/example.test.conf
cp "$conf" /tmp/original
sed -i '/Include /a\    Header always set Strict-Transport-Security "max-age=31536000"' "$conf"
apache2ctl configtest && apache2ctl graceful
sleep 1
page www.example.test '' > /tmp/headers
grep -iq 'max-age=31536000' /tmp/headers
cp /tmp/original "$conf"
apache2ctl configtest && apache2ctl graceful
