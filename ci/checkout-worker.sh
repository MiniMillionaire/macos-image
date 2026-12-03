#!/bin/bash
set -euo pipefail
[[ $# -eq 1 && "$1" =~ ^[a-zA-Z0-9][a-zA-Z0-9._/-]*$ ]] || exit 2
[[ -n ${GITHUB_WORKSPACE:-} && -x /opt/homebrew/bin/gh ]] || exit 2
target="$GITHUB_WORKSPACE/worker-source"
[[ ! -e "$target" ]] || {
  printf '%s\n' 'Worker checkout already exists; refusing to overwrite it.' >&2
  exit 1
}
git init "$target"
git -C "$target" remote add origin https://github.com/MiniMillionaire/mini-control.git
env -u GH_TOKEN -u GITHUB_TOKEN git -C "$target" \
  -c credential.helper= \
  -c 'credential.helper=!/opt/homebrew/bin/gh auth git-credential' \
  fetch --depth=1 origin "$1"
git -C "$target" checkout --detach FETCH_HEAD
