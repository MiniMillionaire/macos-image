#!/bin/bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd -P)
version=$1
work=$2
evidence="$work/evidence"
miso="$work/bin/miso"
config="$root/config/miso/$version"
profile="$config/profile.json"
target=$(jq -ce .target "$profile")
username=$(jq -er .username "$config/image.json")
[[ $("$miso" --version) == 0.5.27 && ! -e "$work/base" ]]
/usr/bin/codesign --verify --strict "$miso"
builder_group=$(diskutil info -plist /System/Volumes/Data | plutil -extract APFSVolumeGroupID raw -)
target_group=$(jq -er .volume_group_uuid "$work/vanilla/manifest.json")
[[ "$builder_group" =~ ^[[:xdigit:]-]{36}$ && "$target_group" =~ ^[[:xdigit:]-]{36}$ &&
  $(printf '%s' "$builder_group" | tr '[:lower:]' '[:upper:]') != "$(printf '%s' "$target_group" | tr '[:lower:]' '[:upper:]')" ]] || {
  printf '%s\n' 'The builder and stopped target must have separate APFS volume groups.' >&2; exit 1
}
jq -e --argjson target "$target" --slurpfile accepted "$config/acceptance-vanilla.json" \
  '.target == $target and .published_disk.reference == $accepted[0].reference and
   ([.files[] | select(.path == "disk.img") | .bytes] == [$accepted[0].diskShrink.afterBytes])' "$work/vanilla/manifest.json" >/dev/null
privileged() { "$@"; }
source "$root/ci/base-recipe.sh"
"$miso" bundle verify "$work/vanilla" > "$evidence/verified-input.json"
jq -e '.manifestMatches == true and .vmStarted == false' "$evidence/verified-input.json" >/dev/null
if [[ ! -f "$work/boot/journal.json" || ! -f "$work/policy-material/journal.json" ]]; then
  "$miso" base prepare-parent --source "$work/vanilla" --output "$work/parent-boot" > "$evidence/parent-boot.json"
fi
policy
base_recipe
"$miso" base build --source "$work/vanilla" --recipe "$work/recipe.json" --inputs "$work" \
  --output "$work/base" --through-bootstrap > "$evidence/base.json"
