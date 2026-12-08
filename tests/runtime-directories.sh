#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
sed -n '/^runtime_directories() {/,/^}/p' "$root/ci/acceptance/helpers/xcode-runtime-startup.sh" > "$work/helper.sh"
source "$work/helper.sh"
event() { printf '%s\n' "$*"; }
mkdir "$work/real folder"
touch "$work/plain"
ln -s "$work/real folder" "$work/link"
ln -s "$work/not-present" "$work/broken"
for entry in 'real folder' link; do
  jq -n --arg p "$work/$entry" '[{bundlePath:$p}]' > "$work/inventory"
  runtime_directories "$work/inventory" > "$work/id-$entry"
done
cmp "$work/id-real folder" "$work/id-link"
for entry in not-present broken plain; do
  jq -n --arg p "$work/$entry" '[{bundlePath:$p}]' > "$work/inventory"
  if runtime_directories "$work/inventory" > /dev/null 2>&1; then exit 1; fi
done
mv "$work/real folder" "$work/old folder"
mkdir "$work/real folder"
jq -n --arg p "$work/real folder" '[{bundlePath:$p}]' > "$work/inventory"
runtime_directories "$work/inventory" > "$work/replaced"
if cmp -s "$work/replaced" "$work/id-real folder"; then exit 1; fi
printf 'Directory identity, symlink, replacement, plain file and missing path passed.\n'
