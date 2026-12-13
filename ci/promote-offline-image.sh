#!/usr/bin/env bash
set -euo pipefail

[[ $# -le 1 ]] || exit 1

[[ ${IMAGE_PROFILE:-} =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && "$IMAGE_PROFILE" != *..* ]] || exit 1
[[ ${VARIANT:-} == vanilla || ${VARIANT:-} == base || ${VARIANT:-} == xcode ]] || exit 1
[[ ${XCODE_FLAVOR:-full} == full || ${XCODE_FLAVOR:-full} == slim ]] || exit 1
[[ ${REPLACE_EXISTING:-false} == true || ${REPLACE_EXISTING:-false} == false ]] || exit 1
[[ ${BEFORE_ACCEPTANCE:-false} == true || ${BEFORE_ACCEPTANCE:-false} == false ]] || exit 1
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$root/ci/offline-profile.sh"
config="$root/config/miso/$IMAGE_PROFILE"
[[ -d "$config" && ! -L "$config" ]] || exit 1
profile="$config/profile.json"
record_kind=acceptance
if [[ ${BEFORE_ACCEPTANCE:-false} == true ]]; then record_kind=publication; fi
package_variant=$VARIANT
publication_identity=$(offline_publication "$profile")
tag=$(jq -r .tag <<< "$publication_identity")
record="$config/$record_kind-$VARIANT.json"
if [[ "$VARIANT" == xcode ]]; then
  [[ ${XCODE_VERSION:-} =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && "$XCODE_VERSION" != *..* ]] || exit 1
  if [[ ${XCODE_FLAVOR:-full} == slim ]]; then package_variant=slim-xcode; fi
  record="$config/$record_kind-$package_variant-$XCODE_VERSION.json"
  xcode_tag=$XCODE_VERSION
  if [[ "$xcode_tag" =~ ^([0-9]+(\.[0-9]+)*)(beta|rc)([0-9]*)$ ]]; then
    xcode_tag="${BASH_REMATCH[1]}-${BASH_REMATCH[3]}${BASH_REMATCH[4]}"
  fi
  tag="$tag-xcode$xcode_tag"
fi
[[ "$tag" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || exit 1
record=${1-"$record"}
if [[ "$VARIANT" == xcode ]]; then
  configuration=$(xcode_defaults miso "$config/xcode-$XCODE_VERSION.json" "${XCODE_FLAVOR:-full}")
  if ! jq -e --argjson configuration "$configuration" --arg flavor "${XCODE_FLAVOR:-full}" \
    '.xcodeConfiguration == $configuration and (.xcodeFlavor // "full") == $flavor' "$record" >/dev/null; then
    printf 'Accepted Xcode configuration does not match the requested MISO profile.\n' >&2
    exit 1
  fi
fi
if (( $# )); then
  [[ -f "$record" && ! -L "$record" ]] || exit 1
  [[ ${BEFORE_ACCEPTANCE:-false} == false && ${REPLACE_EXISTING:-false} == false ]] || exit 1
  [[ ${BUILD_RUN:?} =~ ^[0-9]+$ && "$EXPECTED_CANDIDATE" == "$BUILD_RUN-"* &&
     ${EXPECTED_CANDIDATE#*-} =~ ^[1-9][0-9]*$ && "$ACCEPTANCE_ATTEMPT" =~ ^[1-9][0-9]*$ ]] || exit 1
  runs="https://github.com/$GITHUB_REPOSITORY/actions/runs"
  jq -e --arg build "$runs/$BUILD_RUN" --arg acceptance "$runs/$GITHUB_RUN_ID" \
    --arg attempt "$ACCEPTANCE_ATTEMPT" --arg candidate "$EXPECTED_CANDIDATE" \
    --arg reference "$EXPECTED_REFERENCE" --arg profile "$IMAGE_PROFILE" '
    .schemaVersion == 1 and .profile == $profile and .reference == $reference and
    .buildRun == $build and .buildCandidate == $candidate and
    .acceptanceRun == $acceptance and .acceptanceAttempt == $attempt and
    .runtime.review == null and .publicationApproval == null
  ' "$record" >/dev/null
  jq -e --arg variant "$VARIANT" -f "$root/ci/acceptance/two-boot.jq" "$record" >/dev/null
fi
security=$(base_security_profile "$profile")
if [[ "$VARIANT" != vanilla && "$security" != legacy ]]; then
  /usr/bin/python3 "$root/ci/acceptance/stock_ca.py" "$record" "${profile%/*}"
  [[ ${BEFORE_ACCEPTANCE:-false} == false ]] || exit 1
  jq -e --arg variant "$VARIANT" -f "$root/ci/acceptance/two-boot.jq" "$record" >/dev/null
fi
offline_receipt_matches_profile "$record" "$profile" "$IMAGE_PROFILE"
jq -L "$root/ci" -e 'include "disk-shrink"; .diskShrink | valid_disk_shrink' "$record" >/dev/null
jq -e --argjson target "$(jq .target "$profile")" --arg variant "$VARIANT" '
  .target == $target and .variant == $variant and
  (if .variant == "xcode" and .constructionVMStarted == true then
    .componentInstallation.method == "xcodebuild" and .componentInstallation.completed == true and
    .componentInstallation.vmStopped == true and .componentInstallation.sourceUnchanged == true and
    (.runtime.checks | index("runtime-startup") != null)
   else .constructionVMStarted == false end)
' "$record" >/dev/null
if [[ ${BEFORE_ACCEPTANCE:-false} == true ]]; then
  jq -e --arg actor "$GITHUB_ACTOR" '
    .uploaded == true and .runtimeVerified == false and .acceptanceStatus == "pending" and
    .publicationApproval.approvedBy == $actor and .publicationApproval.beforeAcceptance == true
  ' "$record" >/dev/null
else
  jq -e '
  .anonymousDownloadVerified == true and
  (.runtime.exitCode == 0 or
    (.runtime.exitCode == 1 and .runtime.review.accepted == true and
     .runtime.review.approvedBy == "cocoa-xu" and
     .runtime.review.failedChecks == ["notification-center"] and
     .runtime.review.supplementalExitCode == 0)) and .runtime.vmStopped == true and
  .runtime.sourceUnchanged == true and .runtime.rosettaInstalled == false and
  .runtime.manualGuestRepair == false and
  (.runtime.checks | index("credential-rotation-before-cold-boot") != null) and
  (.runtime.checks | index("credential-rotation-after-cold-boot") != null)
' "$record" >/dev/null
fi
reference=$(jq -er .reference "$record")
repository="$(jq -er .repository "$profile")-$package_variant"
digest=${reference##*@}
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ && "$reference" == "$repository@$digest" ]] || exit 1
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
printf '{}\n' > "$scratch/anonymous.json"
printf '{}\n' > "$scratch/registry.json"
[[ $(oras resolve "$reference" --registry-config "$scratch/anonymous.json") == "$digest" ]] || exit 1
published="$repository:$tag"
existing=
if existing=$(oras resolve "$published" --registry-config "$scratch/anonymous.json" 2> "$scratch/existing.log"); then
  if [[ "$existing" != "$digest" && ${REPLACE_EXISTING:-false} != true ]]; then
    printf 'Refusing to replace existing tag without replace_existing: %s\n' "$published" >&2
    exit 1
  fi
else
  oras repo tags "$repository" --registry-config "$scratch/anonymous.json" > "$scratch/tags.txt"
  if grep -Fxq -- "$tag" "$scratch/tags.txt"; then
    cat "$scratch/existing.log" >&2
    exit 1
  fi
fi
if [[ "$existing" != "$digest" ]]; then
  printf '%s' "$GH_TOKEN" | oras login ghcr.io --username "$GITHUB_ACTOR" \
    --password-stdin --registry-config "$scratch/registry.json"
  oras tag "$reference" "$tag" --registry-config "$scratch/registry.json"
fi
[[ $(oras resolve "$published" --registry-config "$scratch/anonymous.json") == "$digest" ]] || exit 1
if [[ -n "$existing" && "$existing" != "$digest" ]]; then
  printf 'Replaced %s: %s -> %s.\n\n' "$published" "$existing" "$digest" >> "$GITHUB_STEP_SUMMARY"
fi
build_run=$(jq -er '.buildRun | split("/") | last' "$record")
[[ "$build_run" =~ ^[0-9]+$ ]] || exit 1
candidate_prefix="miso-$(jq -r .tag <<< "$publication_identity")"
if [[ "$VARIANT" == xcode ]]; then candidate_prefix="$candidate_prefix-xcode-$XCODE_VERSION"; fi
cleanup_attempt=
if (( $# )); then cleanup_attempt=${EXPECTED_CANDIDATE#*-}; fi
CANDIDATE_ATTEMPT="$cleanup_attempt" bash "$root/ci/cleanup-offline-candidates.sh" "$repository" "$tag" "$digest" "$candidate_prefix-$build_run-"
if jq -e '.supersededCandidate != null' "$record" >/dev/null; then
  previous=$(jq -er .supersededCandidate.reference "$record")
  previous_run=$(jq -er .supersededCandidate.run "$record")
  previous_digest=${previous##*@}
  [[ "$previous" == "$repository@$previous_digest" && "$previous_run" =~ ^[0-9]+-[0-9]+$ ]] || exit 1
  if (( $# )); then cleanup_attempt=${previous_run#*-}; fi
  CANDIDATE_ATTEMPT="$cleanup_attempt" bash "$root/ci/cleanup-offline-candidates.sh" "$repository" "$tag" "$digest" \
    "$candidate_prefix-${previous_run%-*}-" "$previous_digest"
fi
printf 'Published %s at %s.\n\n' "$published" "$digest" >> "$GITHUB_STEP_SUMMARY"
if [[ ${BEFORE_ACCEPTANCE:-false} == true ]]; then
  printf 'Published at the recorded owner request. VM acceptance is pending.\n' >> "$GITHUB_STEP_SUMMARY"
fi
