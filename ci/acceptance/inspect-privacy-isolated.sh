#!/bin/bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/../.." && pwd -P)
version=${1:?Missing image profile}
disk=${2:?Missing stopped disk}
[[ "$version" == 26.7.5 && $(id -u) != 0 && "$disk" == /*/disk.img &&
   -f "$disk" && ! -L "$disk" && "${disk%/*}" == "$(cd "${disk%/*}" && pwd -P)" ]]
status=0
pids=$(/usr/sbin/lsof -t "$disk") || status=$?
[[ "$status" == 1 && -z "$pids" ]]
/usr/bin/hdiutil info -plist | plutil -convert json -o - - |
  jq -e --arg disk "$disk" 'all(.images[]?; ."image-path" != $disk)' >/dev/null
snapshot() { stat -f '%i %z %b %.9Fm %.9Fc' "$1"; }
before=$(snapshot "$disk")
job=$(mktemp -d "${disk%/*}/../.privacy-inspection.XXXXXXXX")
mkdir -p "$job/share/image" "$job/read-only/ci/acceptance" "$job/read-only/ci/construction/bottle-layer"
cp "$root/ci/checkpoint-builder.sh" "$job/read-only/ci/"
cp "$root/ci/acceptance/stock-privacy.py" "$job/read-only/ci/acceptance/"
cp "$root/ci/construction/bottle-layer/"{factory_vm,software_common,software_volume}.py \
  "$job/read-only/ci/construction/bottle-layer/"
cp -c "$disk" "$job/share/image/disk.img"
[[ ! "$disk" -ef "$job/share/image/disk.img" ]]
clone_before=$(snapshot "$job/share/image/disk.img")
/bin/bash "$root/ci/checkpoint-builder.sh" "$version" "$job" \
  "$HOME/.local/share/macos-image/ci-fixtures/25G72" "$job/read-only" inspect-privacy >&2
[[ $(snapshot "$disk") == "$before" && $(snapshot "$job/share/image/disk.img") == "$clone_before" ]]
jq -e 'select((.dataVolumeUUID | type == "string") and (.stores | keys == ["admin","system"]) and
  all(.stores[]; .explicitAllowCount == 0)) |
  . + {inspectionMethod:"read-only-data-in-isolated-helper",helperVmStarted:true,sourceUnchanged:true}' "$job/build.log"
rm -r "$job"
