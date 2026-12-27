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
clone_published_parent() {
  local receipt source state directory file
  for receipt in "$HOME"/.local/share/macos-image/publications/*/publication.json; do
    [[ -f "$receipt" && ! -L "$receipt" ]] || continue
    jq -e --arg reference "$reference" '.reference == $reference and .status == "published" and
      .anonymousManifestVerified == true and .anonymousConfigVerified == true and
      (.acceptance.variant == "base" or .acceptance.variant == "vanilla")' \
      "$receipt" >/dev/null || continue
    directory=${receipt%/*}
    [[ -f "$directory/source-directory.txt" && -f "$directory/source-state.txt" ]] || continue
    source=$(cat "$directory/source-directory.txt") || return 1
    [[ "$source" == /* && -d "$source" && "$(cd "$source" && pwd -P)" == "$source" ]] || continue
    [[ $(stat -f %d "$source") == "$(stat -f %d "$work")" ]] || continue
    state=$(snapshot "$source") || continue
    [[ "$state" == "$(cat "$directory/source-state.txt")" ]] || continue
    mkdir -p "$work/parent-download/vm" || return 1
    for file in disk.img nvram.bin config.json; do
      cp -c "$source/$file" "$work/parent-download/vm/$file" || return 1
    done
    [[ "$(snapshot "$source")" == "$state" ]] || return 1
    jq -n --arg reference "$reference" '{reference:$reference,source:"local-publication",transferredBytes:0}' \
      > "$evidence/parent-download.json" || return 1
    return 0
  done
  return 2
}
if [[ -e "$parent" || -L "$parent" ]]; then
  [[ -d "$parent" && ! -L "$parent" && $(cat "$parent/reference.txt") == "$reference" ]] || exit 1
  current=$(snapshot "$parent/vm")
  [[ "$current" == "$(cat "$parent/state.txt")" ]] || exit 1
else
  status=0
  clone_published_parent || status=$?
  if [[ "$status" == 2 ]]; then
    miso bundle pull "$reference" --output "$work/parent-download" --concurrency "${MISO_TRANSFER_CONCURRENCY:-8}" \
      > "$evidence/parent-download.json"
  elif [[ "$status" != 0 ]]; then
    exit "$status"
  fi
  printf '%s\n' "$reference" > "$work/parent-download/reference.txt"
  snapshot "$work/parent-download/vm" > "$work/parent-download/state.txt"
  mv "$work/parent-download" "$parent"
fi
printf '%s\n' "$parent"
