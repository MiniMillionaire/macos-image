#!/bin/bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd -P)
version=$1 candidate=$2 evidence=$3
case "$version" in 26.6|26.6.1|26.7.5) ;; *) exit 1 ;; esac
disk="$candidate/disk.img"
[[ $(id -u) != 0 && "$candidate" == /* && "$candidate" == "$(cd "$candidate" && pwd -P)" &&
   -f "$disk" && ! -L "$disk" && "$(stat -f %z "$disk")" == 220000000000 ]]
if ! python3 "$root/ci/grow-tart-image.py" --check "$disk" 220000000000 > "$evidence/construction-disk.json"; then
  job=$(mktemp -d "$(dirname "$candidate")/.xcode-grow.XXXXXXXX")
  mkdir -p "$job/share/image" "$job/readonly/ci"
  cp "$root/ci/"{checkpoint-builder.sh,grow-tart-image.py} "$job/readonly/ci/"
  state=$(stat -f '%i %z %.9Fm %.9Fc' "$disk")
  cp -c "$disk" "$job/share/image/disk.img"
  [[ ! "$disk" -ef "$job/share/image/disk.img" ]]
  /bin/bash "$root/ci/checkpoint-builder.sh" "$version" "$job" "$HOME/.local/share/macos-image/ci-fixtures/25G72" "$job/readonly" xcode-grow
  python3 "$root/ci/grow-tart-image.py" --check "$job/share/image/disk.img" 220000000000 > "$evidence/construction-disk.json"
  [[ $(stat -f '%i %z %.9Fm %.9Fc' "$disk") == "$state" ]]
  mv -f "$job/share/image/disk.img" "$disk"
  cp "$job/build.log" "$evidence/construction-disk.log"
  rm -r "$job"
fi
