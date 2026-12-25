#!/usr/bin/env bash
set -euo pipefail

ssh-keygen -A
scripts/site-setup.sh example.test --ssh-host server > /run/setup
sed -n '/^-----BEGIN OPENSSH PRIVATE KEY-----$/,/^-----END OPENSSH PRIVATE KEY-----$/p' /run/setup > /credentials/key
grep '^server ssh-' /run/setup > /credentials/known_hosts
chmod 600 /credentials/key
rm /run/setup

python3 edge/deploy.py server --config tests/edge.yaml --render-only /edge
# Keep the rendered routes intact. No ACME resolver runs in this stack.
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc -days 1 \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -subj '/CN=Test CA' -keyout /run/ca.key -out /credentials/ca.pem
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -noenc \
  -subj '/CN=example.test' -keyout /edge/test.key -out /run/test.csr
openssl x509 -req -days 45 -in /run/test.csr -CA /credentials/ca.pem -CAkey /run/ca.key \
  -extfile <(echo 'subjectAltName=DNS:example.test,DNS:www.example.test') -out /edge/test.crt
cat > /edge/dynamic/test.yml <<EOF
tls:
  certificates:
    - certFile: /edge/test.crt
      keyFile: /edge/test.key
EOF

apache2ctl start
bin/site-hosting apache install --reinstall
bin/site-hosting apache install
bin/site-hosting apache status
scripts/site-apply-conf.sh --shared --yes
exec /usr/sbin/sshd -D -e
