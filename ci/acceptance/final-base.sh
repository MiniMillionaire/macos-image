#!/bin/bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/../.." && pwd -P)
source "$root/ci/image-storage.sh"
export IMAGE_STORAGE_DIRECTORY="${IMAGE_STORAGE_DIRECTORY:-$HOME/.local/share}"
image_storage_paths
runs=$(dirname "$(dirname "$IMAGE_BUILD_WORKSPACE")")
bound=$(python3 -B "$root/ci/acceptance/final-base.py" "${1:?Missing finalization artifact}" "$runs" "$(command -v miso)")
export MACOS_VERSION IMAGE_PROFILE PUBLICATION_TAG LOCAL_PUBLICATION
MACOS_VERSION=$(jq -er '.version | select(. == "26.6" or . == "26.6.1")' <<< "$bound")
IMAGE_PROFILE=$MACOS_VERSION
PUBLICATION_TAG=$MACOS_VERSION
sha=$(jq -er '.constructionSHA256 | select(test("^[0-9a-f]{64}$"))' <<< "$bound")
LOCAL_PUBLICATION="protected-$MACOS_VERSION-base-$sha"
export ACCEPTANCE_WORKSPACE="$IMAGE_ACCEPTANCE_WORKSPACE" IMAGE_TYPE=base VARIANT=base IMAGE_PRERELEASE=false
directory="$HOME/.local/share/macos-image/publications/$LOCAL_PUBLICATION"
if [[ ! -e "$directory" ]]; then
  /bin/bash "$root/ci/acceptance/prepare-local.sh" "$(jq -er .image <<< "$bound")" "$(jq -er .evidence <<< "$bound")"
  unset GH_TOKEN GITHUB_TOKEN
  /bin/bash "$root/ci/acceptance/run.sh"
  /bin/bash "$root/ci/acceptance/record-local.sh"
fi
jq -e --arg sha "$sha" '.constructionSHA256 == $sha' "$directory/acceptance.json" >/dev/null
/bin/bash "$root/ci/publish-local-image.sh" --check
cp "$directory/acceptance.json" "$RUNNER_TEMP/final-base-acceptance.json"
printf 'publication=%s\nprofile=%s\n' "$LOCAL_PUBLICATION" "$IMAGE_PROFILE" >> "$GITHUB_OUTPUT"
if [[ -s "$ACCEPTANCE_WORKSPACE/runtime/runtime-status.json" && -d "$ACCEPTANCE_WORKSPACE/tart/vms/acceptance" ]]; then
  jq -e '.exitCode == 0 and .vmStopped and .sourceUnchanged' "$ACCEPTANCE_WORKSPACE/runtime/runtime-status.json" >/dev/null
  TART_HOME="$ACCEPTANCE_WORKSPACE/tart" "$ACCEPTANCE_WORKSPACE/tools/tart.app/Contents/MacOS/tart" delete acceptance
fi
