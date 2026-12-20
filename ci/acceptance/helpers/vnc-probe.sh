#!/bin/bash
set -eu
[[ $# -gt 0 ]] || exit 64
for delay in 1 2 4 8 8 0; do
  status=0
  "$@" || status=$?
  if [[ "$status" != 3 || "$delay" == 0 ]]; then exit "$status"; fi
  sleep "$delay"
done
