#!/usr/bin/env bash
set -eo pipefail

commit=$(git rev-parse HEAD)
{
  echo "## Check live site"
  echo
  echo "URL \`$URL\`  "
  echo "File \`$FILE\`  "
  echo "Commit \`$commit\`"
  echo
  if [[ "$GITHUB_EVENT_NAME" == workflow_run ]]; then
    echo "The deploy succeeded. Nothing was rolled back."
  else
    echo "Manual check. Nothing was deployed or rolled back."
  fi
  echo
} >> "$GITHUB_STEP_SUMMARY"

if [[ ! -f "$FILE" || -L "$FILE" ]]; then
  echo "::error::$FILE is missing or isn't a regular file at $commit."
  exit 1
fi

body=$(mktemp)
trap 'rm -f "$body"' EXIT
for attempt in {1..5}; do
  if response=$(curl -q --silent --globoff --proto '=https' --connect-timeout 5 --max-time 20 \
      --output "$body" --write-out '%{http_code} %{time_namelookup} %{time_appconnect}' -- "$URL"); then
    status=${response%% *}
    case "$status" in
      200)
        if cmp -s -- "$FILE" "$body"; then
          echo "$attempt. HTTP 200, body matches the commit." >> "$GITHUB_STEP_SUMMARY"
          exit 0
        fi
        result="HTTP 200, content differs from $FILE at $commit" ;;
      301|302|303|307|308) result="Unexpected redirect (HTTP $status)" ;;
      *) result="Unexpected HTTP status $status" ;;
    esac
  else
    code=$?
    case "$code" in
      5|6) result="DNS lookup failed" ;;
      51|58|60|77|83|90|91) result="TLS certificate check failed" ;;
      35) result="TLS connection failed during the handshake" ;;
      28)
        # A phase that curl never finished has the time 0.
        # Connecting and TLS share a message: curl 8.18 sets its
        # connect time only once TLS is up.
        read -r _ dns tls <<< "$response"
        if [[ ! "$dns" =~ [1-9] ]]; then result="DNS lookup timed out"
        elif [[ ! "$tls" =~ [1-9] ]]; then result="Connection or TLS handshake timed out"
        else result="Connected, but the full response didn't arrive within 20 seconds"
        fi ;;
      *) result="Connection failed (curl $code)" ;;
    esac
  fi
  echo "$attempt. $result" >> "$GITHUB_STEP_SUMMARY"
  if (( attempt < 5 )); then sleep 10; fi
done
echo "::error::Live check failed after 5 attempts. $result"
exit 1
