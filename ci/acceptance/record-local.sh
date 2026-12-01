#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd -P)
work=${ACCEPTANCE_WORKSPACE:?}
[[ "$LOCAL_PUBLICATION" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && "$LOCAL_PUBLICATION" != *..* ]] || exit 1
[[ $(stat -f '%i %z %b %.9Fm %.9Fc' "$work/tart/vms/source/"{disk.img,nvram.bin,config.json}) == \
  "$(cat "$work/evidence/prepared-source-state.txt")" ]] || exit 1
/bin/bash "$root/ci/acceptance/record.sh"
jq -e --arg variant "$IMAGE_TYPE" '
  .runtime.exitCode == 0 and .runtime.manualGuestRepair == false and
  .runtime.authenticationAndInputVerified == true and
  .runtime.bootEvents.acceptance == 2 and
  (["health-boot-1", "health-boot-2", "original-requirements", "compile", "health", "final-desktop",
    "credential-rotation-before-cold-boot", "credential-rotation-after-cold-boot"] - .runtime.checks | length == 0) and
  (if $variant != "vanilla" then ["base-tools", "tcc", "safari"] - .runtime.checks | length == 0 else true end) and
  (if $variant == "xcode" then ["runtime-startup", "xcode-tools", "xcode-gui"] - .runtime.checks | length == 0 else true end)
' "$work/evidence/acceptance.json" >/dev/null
directory="$HOME/.local/share/macos-image/publications/$LOCAL_PUBLICATION"
[[ ! -e "$directory" && ! -L "$directory" ]] || exit 1
umask 077
mkdir -p "$(dirname "$directory")"
staging=$(mktemp -d "$directory.pending.XXXXXX")
trap 'rm -rf "$staging"' EXIT
jq --arg miso "${MISO_VERSION:?}" --arg tag "${PUBLICATION_TAG:?}" \
  --argjson prerelease "${IMAGE_PRERELEASE:?}" \
  --slurpfile shrink "$work/evidence/disk-shrink.json" '
  . + {schemaVersion:1,misoVersion:$miso,customTag:$tag,prerelease:$prerelease,
    reviewAccepted:true,reviewMethod:"automated-functional-acceptance",diskShrink:$shrink[0]} |
  .variant = (if .variant == "xcode" and .xcodeFlavor == "slim" then "xcode-slim" else .variant end) |
  del(.anonymousDownloadVerified, .reference)
' "$work/evidence/acceptance.json" > "$staging/acceptance.json"
cp "$work/evidence/disk-shrink.json" "$staging/disk-shrink.json"
printf '%s\n' "$work/tart/vms/source" > "$staging/source-directory.txt"
cp "$work/evidence/prepared-source-state.txt" "$staging/source-state.txt"
LOCAL_PUBLICATION=$(basename "$staging") /bin/bash "$root/ci/publish-local-image.sh" --check
mv "$staging" "$directory"
