#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
source "$root/ci/image-storage.sh"
requirements=${1:?Runtime requirements required}
cache=${2:?Cache required}
stage=${3:?Staging directory required}
image_storage_require_directory "$cache"
image_storage_require_directory "$stage"
image_storage_require_same_volume "$cache" "$stage"
valid_export() (
  local directory=$1 build=$2 version=$3 platform=$4
  [[ -d "$directory" && ! -L "$directory" ]] || return 1
  shopt -s nullglob dotglob
  local entries=("$directory"/*)
  [[ ${#entries[@]} == 1 && ! -L "${entries[0]}" ]] || return 1
  if [[ "$platform" == MetalToolchain ]]; then
    local bundle="${entries[0]}" info="${entries[0]}/ExportMetadata.plist"
    [[ "$bundle" == "$directory/MetalToolchain-$build.exportedBundle" && -d "$bundle" ]] || return 1
    local special payloads=("$bundle"/Restore/*.dmg)
    special=$(find "$bundle" ! -type d ! -type f -print -quit) || return 1
    [[ -z "$special" && ${#payloads[@]} == 1 && -s "${payloads[0]}" ]] || return 1
    plutil -extract assetType.metalToolchain json -o /dev/null "$info" &&
      [[ $(plutil -extract buildUpdateVersion raw "$info") == "$build" ]]
    return
  fi
  case "${entries[0]}" in
    *.dmg) [[ -f "${entries[0]}" && -s "${entries[0]}" ]] ;;
    *.exportedBundle|*.exportBundle)
      [[ -d "${entries[0]}" && -n $(find "${entries[0]}" -type f -print -quit) ]] || return 1
      local special
      special=$(find "${entries[0]}" ! -type d ! -type f -print -quit) || return 1
      [[ -z "$special" ]] || return 1
      local info="${entries[0]}/ExportedMetadata.plist"
      [[ $(plutil -extract MobileAssetProperties.Build raw "$info") == "$build" &&
        $(plutil -extract MobileAssetProperties.SimulatorVersion raw "$info") == "$version" ]] ;;
    *) return 1 ;;
  esac
)
rows=$(jq -er '(select((.runtimeInstallation // "cached-import") == "cached-import") | .runtimes[] | [.platform,.build,.version]),
  (select(has("metalToolchainBuild")) | ["MetalToolchain",.metalToolchainBuild,""]) | @tsv' "$requirements")
while IFS=$'\t' read -r platform build version; do
  case "$platform" in
    iOS|watchOS|tvOS|visionOS) download=(-downloadPlatform "$platform" -buildVersion "$build" -architectureVariant arm64) ;;
    MetalToolchain) download=(-downloadComponent "$platform" -buildVersion "$build") ;;
    *) exit 1 ;;
  esac
  [[ "$build" =~ ^[0-9]{2}[A-Z][0-9]{1,6}[a-z]?$ ]] || exit 1
  key="$platform-$build"
  if [[ ! -e "$cache/$key" && ! -L "$cache/$key" ]]; then
    temporary=$(mktemp -d "$cache/.incoming.XXXXXXXX")
    trap 'rm -rf "$temporary"' EXIT
    mkdir "$temporary/export"
    if xcodebuild "${download[@]}" -exportPath "$temporary/export" &&
      valid_export "$temporary/export" "$build" "$version" "$platform"; then
      /usr/bin/python3 - "$temporary/export" "$cache/$key" <<'PYTHON'
import errno, os, sys
try:
    os.rename(sys.argv[1], sys.argv[2])
except OSError as error:
    if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
        raise
PYTHON
    else
      if [[ "$platform" == MetalToolchain ]]; then
        printf 'Could not stage the pinned Metal Toolchain %s.\n' "$build" >&2
        exit 1
      fi
      printf 'Host export unavailable for %s. The guest will download this build.\n' "$key" >&2
    fi
    rm -r "$temporary"
    trap - EXIT
  fi
  if [[ -e "$cache/$key" || -L "$cache/$key" ]]; then
    valid_export "$cache/$key" "$build" "$version" "$platform" || exit 1
    cp -cR "$cache/$key" "$stage/$key"
  fi
done <<< "$rows"
