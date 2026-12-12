#!/usr/bin/env bash
# GitHub supplies the run step as a temporary script.
set -eo pipefail
log=$(mktemp)
trap 'rm -f "$log"' EXIT

bash --noprofile --norc -eo pipefail "$1" 2>&1 | tee "$log"
# Ignore terminal colors but preserve them in the live log.
sed -E $'s/\033\\[[0-9;]*m//g' "$log" |
    awk '/ERROR:/ { failed = 1 } END { exit failed }'
