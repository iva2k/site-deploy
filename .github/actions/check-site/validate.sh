#!/usr/bin/env bash
set -eo pipefail

if [[ ! "$URL" =~ ^https://[^/?#[:space:]]+ || "$URL" =~ [[:space:]] || "$URL" == *'`'* ]]; then
  echo "::error::Use a canonical HTTPS URL."
  exit 1
fi
# The path becomes a single, root-anchored sparse-checkout pattern.
if [[ ! "$FILE" =~ ^[[:alnum:]_./+\ -]+$ || "/$FILE/" =~ /(\.|\.\.|\.git)?/ ]]; then
  echo "::error::Use a plain repository-relative file path."
  exit 1
fi
