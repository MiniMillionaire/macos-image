#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd -P)
source "$root/ci/image-storage.sh"
source "$root/ci/offline-profile.sh"
image_storage_paths
work="${ACCEPTANCE_WORKSPACE:?}"
[[ "$work" == "$IMAGE_ACCEPTANCE_WORKSPACE" && ! -e "$work" && ! -L "$work" ]] || exit 1
[[ "$BUILD_RUN" =~ ^[0-9]+$ ]] || exit 1
[[ "$MACOS_VERSION" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && "$MACOS_VERSION" != *..* ]] || exit 1
profile="$root/config/miso/$MACOS_VERSION/profile.json"
[[ -f "$profile" && ! -L "$(dirname "$profile")" ]] || exit 1
[[ "$IMAGE_TYPE" == vanilla || "$IMAGE_TYPE" == base || "$IMAGE_TYPE" == xcode ]] || exit 1
[[ "$XCODE_FLAVOR" == full || "$XCODE_FLAVOR" == slim ]] || exit 1
image_storage_require_directory "$work"
image_storage_require_directory "$IMAGE_CACHE_ROOT/acceptance"
image_storage_require_same_volume "$work" "$IMAGE_CACHE_ROOT/acceptance"
printf 'Acceptance workspace: %s\nImage cache: %s\n' "$work" "$IMAGE_CACHE_ROOT"
mkdir -p "$work/cloud" "$work/tools" "$work/tart/vms" "$work/evidence"
endpoint="repos/$GITHUB_REPOSITORY/actions/runs/$BUILD_RUN"
if [[ -n ${BUILD_RUN_ATTEMPT:-} ]]; then
  [[ "$BUILD_RUN_ATTEMPT" =~ ^[1-9][0-9]*$ ]] || exit 1
  endpoint="$endpoint/attempts/$BUILD_RUN_ATTEMPT"
fi
gh api "$endpoint" | jq -e --arg id "$BUILD_RUN" --arg repo "$GITHUB_REPOSITORY" \
  --argjson publish "${PUBLISH_AFTER_ACCEPTANCE:-false}" --arg actor "${TRUSTED_ACTOR:-cocoa-xu}" '
  select((.id | tostring) == $id and .repository.full_name == $repo and .status == "completed" and
    (.conclusion == "success" or .conclusion == "failure") and .head_branch == "main" and
    .path == ".github/workflows/offline-image.yml" and
    (if $publish then .conclusion == "success" and .event == "workflow_dispatch" and
      .head_repository.full_name == $repo and .actor.login == $actor and .triggering_actor.login == $actor
     else true end)) |
  {status,conclusion,headBranch:.head_branch,headSha:.head_sha,workflowName:.name,attempt:.run_attempt,
   url:("https://github.com/" + $repo + "/actions/runs/" + $id)}
' > "$work/evidence/build-run.json"
attempt=$(jq -er .attempt "$work/evidence/build-run.json")
[[ "$attempt" =~ ^[1-9][0-9]*$ && ( -z ${BUILD_RUN_ATTEMPT:-} || "$BUILD_RUN_ATTEMPT" == "$attempt" ) ]] || exit 1
pattern="offline-$MACOS_VERSION-$IMAGE_TYPE-$BUILD_RUN-$attempt"
if [[ "$IMAGE_TYPE" == xcode ]]; then
  [[ "$XCODE_VERSION" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && "$XCODE_VERSION" != *..* ]] || exit 1
  pattern="offline-$MACOS_VERSION-xcode-$XCODE_VERSION-$XCODE_FLAVOR-$BUILD_RUN-$attempt"
fi
gh run download "$BUILD_RUN" --repo "$GITHUB_REPOSITORY" --name "$pattern" --dir "$work/cloud"
for step in export publish; do
  [[ $(cat "$work/cloud/$step.status") == exit=0 ]] || {
    printf 'Candidate %s did not finish successfully.\n' "$step" >&2
    exit 1
  }
done
publication="$work/cloud/publication.json"
jq -L "$root/ci" -e 'include "disk-shrink"; .diskShrink | valid_disk_shrink' "$publication" >/dev/null
offline_receipt_matches_profile "$publication" "$profile" "$MACOS_VERSION"
package=$IMAGE_TYPE
if [[ "$IMAGE_TYPE" == xcode && "$XCODE_FLAVOR" == slim ]]; then package=slim-xcode; fi
repository="$(jq -er .repository "$root/config/miso/$MACOS_VERSION/profile.json")-$package"
jq -e --arg revision "$(jq -r .headSha "$work/evidence/build-run.json")" \
  --arg repository "$repository" --arg variant "$IMAGE_TYPE" '
  .revision == $revision and .variant == $variant and
  (.uploaded == true or .anonymousDownloadVerified == true) and .runtimeVerified == false and
  (if .variant == "xcode" and .vmStarted == true then
    .componentInstallation.method == "xcodebuild" and .componentInstallation.completed == true and
    .componentInstallation.vmStopped == true and .componentInstallation.sourceUnchanged == true
   else .vmStarted == false end) and
  (.reference | startswith($repository + "@sha256:")) and
  (.reference | test("@sha256:[0-9a-f]{64}$"))' "$publication" >/dev/null
if [[ "$IMAGE_TYPE" == xcode ]]; then
  jq -e --arg version "$XCODE_VERSION" --arg flavor "$XCODE_FLAVOR" \
    '.xcodeVersion == $version and (.xcodeFlavor // "full") == $flavor' "$publication" >/dev/null
fi
{ sw_vers; sysctl hw.model hw.memsize; miso --version; } > "$work/evidence/host.txt"
unset MISO_REGISTRY_USERNAME MISO_REGISTRY_PASSWORD
reference=$(jq -er .reference "$publication")
[[ -z ${EXPECTED_REFERENCE:-} || "$reference" == "$EXPECTED_REFERENCE" ]] || exit 1
if [[ ${PUBLISH_AFTER_ACCEPTANCE:-false} == true ]]; then
  jq -e --arg candidate "$BUILD_RUN-$attempt" '.run == $candidate' "$publication" >/dev/null
  [[ "$reference" == "$repository@${reference##*@}" && ${reference##*@} =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
  printf 'reference=%s\ncandidate=%s\nattempt=%s\n' "$reference" "$BUILD_RUN-$attempt" "$GITHUB_RUN_ATTEMPT" >> "$GITHUB_OUTPUT"
fi
cache="$IMAGE_CACHE_ROOT/acceptance/${reference##*@sha256:}"
[[ ! -L "$cache" ]] || exit 1
if [[ -d "$cache" ]]; then
  [[ $(cat "$cache/reference.txt") == "$reference" ]] || exit 1
  stat -f '%i %z %b %m %c' "$cache/vm/"{disk.img,nvram.bin,config.json} > "$work/evidence/cache-state.txt"
  cmp "$cache/state.txt" "$work/evidence/cache-state.txt"
  printf 'Reusing the unchanged candidate downloaded for the previous VM attempt.\n'
else
  printf 'Downloading candidate for VM acceptance.\n'
  miso bundle pull "$reference" --output "$work/download" \
    --concurrency 8 > "$work/evidence/download.json"
  mkdir -p "$cache"
  mv "$work/download/vm" "$cache/vm"
  cp "$work/evidence/download.json" "$cache/download.json"
  printf '%s\n' "$reference" > "$cache/reference.txt"
  stat -f '%i %z %b %m %c' "$cache/vm/"{disk.img,nvram.bin,config.json} > "$cache/state.txt"
fi
cp "$cache/download.json" "$work/evidence/download.json"
[[ $(stat -f %z "$cache/vm/disk.img") == "$(jq -er .diskShrink.afterBytes "$publication")" ]] || exit 1
printf '%s\n' "$cache" > "$work/evidence/source-cache.txt"
mkdir "$work/tart/vms/source"
for file in disk.img nvram.bin config.json; do
  [[ -f "$cache/vm/$file" && ! -L "$cache/vm/$file" ]] || exit 1
  cp -c "$cache/vm/$file" "$work/tart/vms/source/$file"
done
jq -S '{hardwareModel,ecid,cpuCountMin,memorySizeMin,os,arch,diskFormat}' \
  "$work/tart/vms/source/config.json" > "$work/evidence/downloaded-identity.json"
cmp "$work/cloud/source-identity.json" "$work/evidence/downloaded-identity.json"
/bin/bash "$root/ci/acceptance/tools.sh"
df -h "$work" > "$work/evidence/space-prepared.txt"
