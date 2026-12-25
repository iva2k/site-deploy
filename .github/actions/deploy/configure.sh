#!/usr/bin/env bash
set -eo pipefail

missing=()
[ -n "$SSH_HOST" ] || missing+=(SSH_HOST)
[ -n "$SSH_USER" ] || missing+=(SSH_USER)
[ -n "$SSH_KEY" ] || missing+=(SSH_KEY)
if [ ${#missing[@]} -gt 0 ]; then
  echo "::error::Missing secrets: ${missing[*]}. Define them in this repo's '$ENVIRONMENT' environment, and name each one in the caller's 'secrets:' block."
  exit 1
fi
port=${SSH_PORT:-22}

install -d -m 700 ~/.ssh
printf '%s\n' "$SSH_KEY" | tr -d '\r' > ~/.ssh/id_deploy
chmod 600 ~/.ssh/id_deploy
if [ -n "$SSH_KNOWN_HOSTS" ]; then
  printf '%s\n' "$SSH_KNOWN_HOSTS" | tr -d '\r' > ~/.ssh/known_hosts
else
  echo "::warning::SSH_KNOWN_HOSTS is not set, so this run trusts whatever host key the server presents."
  for attempt in 1 2 3; do
    ssh-keyscan -T 10 -p "$port" -H "$SSH_HOST" > ~/.ssh/known_hosts || true
    if [ -s ~/.ssh/known_hosts ] || [ "$attempt" = 3 ]; then break; fi
    echo "::warning::ssh-keyscan attempt $attempt returned no keys; retrying in 10s"
    sleep 10
  done
  if ! [ -s ~/.ssh/known_hosts ]; then
    echo "::error::ssh-keyscan returned no keys for $SSH_HOST:$port after 3 attempts. See 'Connection timed out' in site-hosting's docs/server-setup.md."
    exit 1
  fi
fi
chmod 600 ~/.ssh/known_hosts

cat > ~/.ssh/config <<EOF
Host deploy-target
  HostName $SSH_HOST
  Port $port
  User $SSH_USER
  IdentityFile ~/.ssh/id_deploy
  IdentitiesOnly yes
  UserKnownHostsFile ~/.ssh/known_hosts
  StrictHostKeyChecking yes
  BatchMode yes
  ConnectTimeout 15
  ControlMaster auto
  ControlPath ~/.ssh/cm-%C
  ControlPersist 5m
  ServerAliveInterval 30
  ServerAliveCountMax 3
EOF
chmod 600 ~/.ssh/config
