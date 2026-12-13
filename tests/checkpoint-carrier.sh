#!/bin/bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd -P)
source "$root/ci/checkpoint-carrier.sh"
job=$(cd "$(mktemp -d)" && pwd -P)
work="$job/input"
mount="$job/mount"
cache_root="$job/cache"
cache="$cache_root/pinned"
incoming=
attached=false
finish() {
  local status=$?
  if [[ "$attached" == true ]]; then hdiutil detach "$mount" >/dev/null || exit 1; fi
  rm -r "$job"
  exit "$status"
}
trap finish EXIT
mkdir -p "$work/vanilla" "$mount" "$cache_root"
for name in aux.bin disk.img hardware-model.bin machine-identifier.bin manifest.json; do
  printf '%s\n' "$name" > "$work/vanilla/$name"
done
reference=ghcr.io/example/image@sha256:$(shasum -a 256 "$work/vanilla/disk.img" | awk '{print $1}')
imported=$(shasum -a 256 "$work/vanilla/manifest.json" | awk '{print $1}')
ensure_input_carrier
state=$(stat -f '%i %z %b %.9Fm %.9Fc' "$cache/workspace.sparseimage")
jq -e --arg ref "$reference" --arg sha "$imported" --arg state "$state" \
  '.reference == $ref and .importedManifestSHA256 == $sha and .state == $state' "$cache/identity.json" >/dev/null
cp -c "$cache/workspace.sparseimage" "$job/derivative.sparseimage"
carrier_mount "$job/derivative.sparseimage" readwrite
[[ $(ls -A "$mount/work") == vanilla && "$volume_uuid" == "$(jq -er .volumeUUID "$cache/identity.json")" ]]
software="$job/software"
mkdir -p "$software/bin"
chmod 0755 "$software" "$software/bin"
printf 'tool\n' > "$software/bin/tool"
chmod 0751 "$software/bin/tool"
printf 'data\n' > "$software/README"
chmod 0644 "$software/README"
ln -s bin/tool "$software/tool"
chmod -h 0700 "$software/tool"
copy_checkpoint_software "$software" "$mount/work/software"
for path in . bin bin/tool README tool; do
  [[ $(stat -f '%Lp' "$software/$path") == "$(stat -f '%Lp' "$mount/work/software/$path")" ]]
done
cmp "$software/README" "$mount/work/software/README"
cmp "$software/bin/tool" "$mount/work/software/bin/tool"
[[ $(readlink "$mount/work/software/tool") == bin/tool ]]
echo changed > "$mount/work/vanilla/disk.img"
carrier_detach
carrier_mount "$cache/workspace.sparseimage" readonly
cmp "$mount/work/vanilla/disk.img" "$work/vanilla/disk.img"
carrier_detach
[[ $(stat -f '%i %z %b %.9Fm %.9Fc' "$cache/workspace.sparseimage") == "$state" ]]
if bash "$root/ci/checkpoint-builder.sh" 26.6 "$job" "$job" "$root" unapproved; then exit 1; fi
[[ ! -d "$job/tart" ]]
printf '%s\n' 'Verified private APFS carrier identity, read-only source and independent writable clone.'
