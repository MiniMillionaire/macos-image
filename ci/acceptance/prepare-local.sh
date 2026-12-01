#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd -P)
source "$root/ci/image-storage.sh"
source "$root/ci/offline-profile.sh"
image_storage_paths
work=${ACCEPTANCE_WORKSPACE:?}
image=${1:?Image directory required}
evidence=${2:?Construction evidence required}
for command in miso gh brew clang swiftc; do command -v "$command" >/dev/null; done
[[ "$work" == "$IMAGE_ACCEPTANCE_WORKSPACE" && ! -e "$work" && ! -L "$work" ]] || exit 1
[[ "$image" == /* && -d "$image" && "$image" == "$(cd "$image" && pwd -P)" ]] || exit 1
[[ "$evidence" == /* && -d "$evidence" && ! -L "$evidence" ]] || exit 1
[[ "$MACOS_VERSION" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && "$MACOS_VERSION" != *..* ]] || exit 1
[[ "$IMAGE_TYPE" == vanilla || "$IMAGE_TYPE" == base || "$IMAGE_TYPE" == xcode ]] || exit 1
profile="$root/config/miso/$MACOS_VERSION/profile.json"
offline_receipt_matches_profile "$evidence/publication.json" "$profile" "$MACOS_VERSION"
jq -e --arg variant "$IMAGE_TYPE" '.variant == $variant and .runtimeVerified == false' "$evidence/publication.json" >/dev/null
/bin/bash "$root/ci/shrink-image.sh" --check "$image" "$evidence/disk-shrink.json"
opened_status=0
opened=$(lsof -t "$image/disk.img") || opened_status=$?
[[ "$opened_status" == 1 && -z "$opened" ]] || exit 1
image_storage_require_directory "$work"
image_storage_require_same_volume "$image" "$work"
mkdir "$work/cloud" "$work/tools" "$work/evidence" "$work/tart"
mkdir -p "$work/tart/vms/source"
cp -R "$evidence/." "$work/cloud/"
snapshot() { stat -f '%i %z %b %.9Fm %.9Fc' "$image/"{disk.img,nvram.bin,config.json}; }
snapshot > "$work/evidence/construction-source-before.txt"
for file in disk.img nvram.bin config.json; do
  [[ -f "$image/$file" && ! -L "$image/$file" ]] || exit 1
  cp -c "$image/$file" "$work/tart/vms/source/$file"
  [[ $(stat -f %i "$image/$file") != "$(stat -f %i "$work/tart/vms/source/$file")" ]] || exit 1
done
snapshot > "$work/evidence/construction-source-after.txt"
cmp "$work/evidence/construction-source-before.txt" "$work/evidence/construction-source-after.txt"
stat -f '%i %z %b %.9Fm %.9Fc' "$work/tart/vms/source/"{disk.img,nvram.bin,config.json} \
  > "$work/evidence/prepared-source-state.txt"
disk="$work/tart/vms/source/disk.img"
jq --arg state "$(stat -f '%i %z %.9Fm %.9Fc' "$disk")" '.diskState = $state' \
  "$evidence/disk-shrink.json" > "$work/evidence/disk-shrink.json"
/bin/bash "$root/ci/shrink-image.sh" --check "$work/tart/vms/source" "$work/evidence/disk-shrink.json"
jq --slurpfile shrink "$work/evidence/disk-shrink.json" '.diskShrink = $shrink[0]' \
  "$evidence/publication.json" > "$work/cloud/publication.json"
jq -n --arg url "https://github.com/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID" \
  --arg revision "$GITHUB_SHA" '{url:$url,headSha:$revision}' > "$work/evidence/build-run.json"
{ sw_vers; sysctl hw.model hw.memsize; miso --version; } > "$work/evidence/host.txt"
/bin/bash "$root/ci/acceptance/tools.sh"
df -h "$work" > "$work/evidence/space-prepared.txt"
