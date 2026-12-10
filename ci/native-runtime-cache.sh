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
valid_export() (
  local directory=$1
  [[ -d "$directory" && ! -L "$directory" ]] || return 1
  shopt -s nullglob dotglob
  local entries=("$directory"/*)
  [[ ${#entries[@]} == 1 && ! -L "${entries[0]}" ]] || return 1
  case "${entries[0]}" in
    *.dmg) [[ -f "${entries[0]}" && -s "${entries[0]}" ]] ;;
    *.exportedBundle|*.exportBundle)
      [[ -d "${entries[0]}" && -n $(find "${entries[0]}" -type f -print -quit) ]] || return 1
      local special
      special=$(find "${entries[0]}" ! -type d ! -type f -print -quit) || return 1
      [[ -z "$special" ]] ;;
    *) return 1 ;;
  esac
)
while IFS= read -r key; do
  if [[ "$action" == prepare ]]; then
    if [[ -e "$cache/$key" || -L "$cache/$key" ]]; then
      valid_export "$cache/$key" || exit 1
      cp -cR "$cache/$key" "$stage/inputs/$key"
    fi
  elif [[ -e "$stage/exports/$key" || -L "$stage/exports/$key" ]]; then
    valid_export "$stage/exports/$key" || exit 1
    if [[ -e "$cache/$key" || -L "$cache/$key" ]]; then
      valid_export "$cache/$key" || exit 1
      continue
    fi
    temporary=$(mktemp -d "$cache/.incoming.XXXXXXXX")
    trap 'rm -rf "$temporary"' EXIT
    cp -cR "$stage/exports/$key" "$temporary/export"
    /usr/bin/python3 - "$temporary/export" "$cache/$key" <<'PYTHON'
import errno, os, sys
try:
    os.rename(sys.argv[1], sys.argv[2])
except OSError as error:
    if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
        raise
PYTHON
    valid_export "$cache/$key" || exit 1
    rm -r "$temporary"
    trap - EXIT
  fi
done <<< "$keys"
