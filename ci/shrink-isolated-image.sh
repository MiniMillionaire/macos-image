#!/bin/bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd -P)
version=${1:?Missing image profile}
source=${2:?Missing stopped Tart image}
receipt=${3:?Missing receipt}
case "$version" in 26.6|26.6.1|26.7.5) ;; *) exit 1 ;; esac
[[ $(id -u) != 0 && "$source" == /* && "$source" == "$(cd "$source" && pwd -P)" &&
   "$receipt" == /* && ! -L "$receipt" ]]
disk="$source/disk.img"
for file in "$disk" "$source/config.json"; do [[ -f "$file" && ! -L "$file" ]]; done
if [[ -f "$receipt" ]]; then
  exec /bin/bash "$root/ci/shrink-image.sh" --check "$source" "$receipt"
fi
fixture="$HOME/.local/share/macos-image/ci-fixtures/25G72"
disk_state() { stat -f '%i %z %.9Fm %.9Fc' "$1"; }
require_closed() {
  local status=0 pids
  pids=$(/usr/sbin/lsof -t "$disk") || status=$?
  [[ "$status" == 1 && -z "$pids" ]] || return 1
  /usr/bin/hdiutil info -plist | plutil -convert json -o - - |
    jq -e --arg disk "$disk" 'all(.images[]?; ."image-path" != $disk)' >/dev/null
}
require_closed
initial=$(disk_state "$disk")
before=$(stat -f %z "$disk")
job=$(mktemp -d "$(dirname "$source")/.isolated-shrink.XXXXXXXX")
printf 'Isolated shrink workspace: %s\n' "$job"
mkdir -p "$job/share/image" "$job/read-only/ci"
cp "$root/ci/"{checkpoint-builder.sh,shrink-image.sh,disk-shrink.jq} "$job/read-only/ci/"
cp "$source/config.json" "$job/share/image/config.json"
python3 - "$disk" "$job/share/image/disk.img" <<'PY'
import ctypes
import os
import sys

libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
if libc.clonefile(os.fsencode(sys.argv[1]), os.fsencode(sys.argv[2]), 0) != 0:
    error = ctypes.get_errno()
    raise OSError(error, os.strerror(error))
PY
if [[ "$version" == 26.7.5 ]]; then
  /bin/bash "$job/read-only/ci/shrink-image.sh" "$job/share/image" "$job/share/disk-shrink.json" > "$job/build.log" 2>&1
else
  /bin/bash "$job/read-only/ci/checkpoint-builder.sh" "$version" "$job" "$fixture" "$job/read-only" shrink
fi
after=$(stat -f %z "$job/share/image/disk.img")
jq -L "$root/ci" -e --argjson before "$before" --argjson after "$after" '
  include "disk-shrink"; valid_disk_shrink and .beforeBytes == $before and .afterBytes == $after
' "$job/share/disk-shrink.json" >/dev/null
[[ "$(disk_state "$disk")" == "$initial" ]]
require_closed
mv -f "$job/share/image/disk.img" "$disk"
temporary=$(mktemp "${receipt}.XXXXXXXX")
jq --arg state "$(disk_state "$disk")" '.diskState = $state' "$job/share/disk-shrink.json" > "$temporary"
/bin/bash "$root/ci/shrink-image.sh" --check "$source" "$temporary"
mv "$temporary" "$receipt"
cp "$job/build.log" "${receipt%.json}-builder.log"
rm -r "$job"
