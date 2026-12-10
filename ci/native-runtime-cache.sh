#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
source "$root/ci/image-storage.sh"
action=${1:?Operation required}
requirements=${2:?Runtime requirements required}
cache=${3:?Cache required}
stage=${4:?Staging directory required}
[[ "$action" == prepare || "$action" == store ]] || exit 1
image_storage_require_directory "$cache"
image_storage_require_directory "$stage"
image_storage_require_same_volume "$cache" "$stage"
for dir in inputs exports; do image_storage_require_directory "$stage/$dir"; done
keys=$(jq -er '.runtimes[] | select((.platform | IN("iOS","watchOS","tvOS","visionOS")) and
  (.build | test("^[0-9]{2}[A-Z][0-9]{1,6}[a-z]?$"))) | .platform + "-" + .build' "$requirements")
[[ $(wc -l <<< "$keys") -eq $(jq '.runtimes | length' "$requirements") ]] || exit 1
while IFS= read -r key; do
  file="$key.dmg"
  if [[ "$action" == prepare ]]; then
    if [[ -e "$cache/$file" || -L "$cache/$file" ]]; then
      [[ -f "$cache/$file" && ! -L "$cache/$file" && -s "$cache/$file" ]] || exit 1
      cp -c "$cache/$file" "$stage/inputs/$file"
    fi
  elif [[ -e "$stage/exports/$file" || -L "$stage/exports/$file" ]]; then
    [[ -s "$stage/exports/$file" && -f "$stage/exports/$file" && ! -L "$stage/exports/$file" ]] || exit 1
    if [[ -f "$cache/$file" && ! -L "$cache/$file" ]]; then continue; fi
    temporary=$(mktemp "$cache/.runtime.XXXXXXXX")
    trap 'rm -f "$temporary"' EXIT
    cp -c "$stage/exports/$file" "$temporary"
    chmod 400 "$temporary"
    if ! ln "$temporary" "$cache/$file"; then
      [[ -f "$cache/$file" && ! -L "$cache/$file" ]] || exit 1
    fi
    rm "$temporary"
    trap - EXIT
  fi
done <<< "$keys"
