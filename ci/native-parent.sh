#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
source "$root/ci/image-storage.sh"
reference=${1:?Pinned parent reference required}
cache=${2:?Cache directory required}
work=${3:?Construction directory required}
evidence=${4:?Evidence directory required}
[[ "$reference" =~ ^ghcr\.io/minimillionaire/[a-z0-9-]+@sha256:[0-9a-f]{64}$ ]] || exit 1
image_storage_require_directory "$cache"
image_storage_require_directory "$work"
image_storage_require_same_volume "$work" "$cache"
parent="$cache/${reference##*@sha256:}"
snapshot() {
  local directory=$1 file
  [[ -d "$directory" && ! -L "$directory" ]] || return 1
  for file in disk.img nvram.bin config.json; do
    [[ -f "$directory/$file" && ! -L "$directory/$file" ]] || return 1
  done
  stat -f '%i %z %b %.9Fm %.9Fc' "$directory/"{disk.img,nvram.bin,config.json}
}
if [[ -e "$parent" || -L "$parent" ]]; then
  [[ -d "$parent" && ! -L "$parent" && $(cat "$parent/reference.txt") == "$reference" ]] || exit 1
  current=$(snapshot "$parent/vm")
  [[ "$current" == "$(cat "$parent/state.txt")" ]] || exit 1
else
  miso bundle pull "$reference" --output "$work/parent-download" --concurrency "${MISO_TRANSFER_CONCURRENCY:-8}" \
    > "$evidence/parent-download.json"
  printf '%s\n' "$reference" > "$work/parent-download/reference.txt"
  snapshot "$work/parent-download/vm" > "$work/parent-download/state.txt"
  mv "$work/parent-download" "$parent"
fi
printf '%s\n' "$parent"
