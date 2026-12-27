#!/bin/bash
set -euo pipefail
version=$1 work=$2 share=$3
case "$version" in 26.6|26.6.1|26.7.5) ;; *) exit 1 ;; esac
inputs='/Volumes/My Shared Files/recipe'
"$inputs/miso" bundle configure-system "$work/source" --output "$work/result" \
  --profile "$inputs/system-policy.json" > "$share/system-policy-result.json"
