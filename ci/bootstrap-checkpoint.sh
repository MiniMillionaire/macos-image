#!/bin/bash

checkpoint_parent() {
  local receipt=$1 reference candidate
  offline_receipt_matches_profile "$receipt" "$profile" "$IMAGE_PROFILE"
  jq -e --arg variant vanilla -f "$root/ci/acceptance/two-boot.jq" "$receipt" >/dev/null
  jq -e -L "$root/ci" 'include "disk-shrink"; .schemaVersion == 1 and .variant == "vanilla"
    and .constructionVMStarted == false and .anonymousDownloadVerified == true
    and .runtime.vmStopped == true and .runtime.sourceUnchanged == true
    and (.diskShrink | valid_disk_shrink)' "$receipt" >/dev/null
  reference=$(jq -er .reference "$receipt")
  candidate=$(jq -er .buildCandidate "$receipt")
  PARENT_RUN=${candidate%-*}
  PARENT_DIGEST=${reference##*@}
  [[ "$candidate" =~ ^[1-9][0-9]*-[1-9][0-9]*$ && "$PARENT_DIGEST" =~ ^sha256:[a-f0-9]{64}$ &&
    "$reference" == "$repository-vanilla@$PARENT_DIGEST" &&
    $(jq -er .buildRun "$receipt") == "https://github.com/$GITHUB_REPOSITORY/actions/runs/$PARENT_RUN" ]]
}

checkpoint_space_kib() {
  local receipt="$config/acceptance-vanilla.json" digest=${PARENT_DIGEST#sha256:}
  local carrier="$IMAGE_CACHE_ROOT/bootstrap-carriers/$digest" parent="$IMAGE_CACHE_ROOT/offline-parents/sha256-$digest-0"
  local software="$IMAGE_CACHE_ROOT/base-software/$os_build"
  if [[ -f "$carrier/identity.json" && -f "$carrier/workspace.sparseimage" && ! -L "$carrier/workspace.sparseimage" &&
    -f "$parent/identity.json" && -f "$parent/bundle/disk.img" && -f "$parent/bundle/manifest.json" &&
    -f "$software/preparation.json" ]] && jq -e --slurpfile accepted "$receipt" --slurpfile parent "$parent/identity.json" \
    --arg state "$(stat -f '%i %z %b %.9Fm %.9Fc' "$carrier/workspace.sparseimage")" \
    --arg manifest "$(shasum -a 256 "$parent/bundle/manifest.json" | awk '{print $1}')" \
    '.reference == $accepted[0].reference and $parent[0].reference == .reference and
     .state == $state and .importedManifestSHA256 == $manifest' "$carrier/identity.json" >/dev/null; then
    jq -er '.diskShrink.reserveBytes * 2 / 1024 | ceil' "$receipt"
  else
    echo 93323264
  fi
}

checkpoint_handoff() {
  local receipt=$1 uuid=$2 path expected journal source recipe
  recipe=$(record recipe.json)
  source=$(record vanilla/manifest.json | jq '.path = "manifest.json"')
  expected=$(for path in 01-static/journal.json 01-static/bundle/manifest.json 02-bootstrap/journal.json \
    02-bootstrap/bundle/manifest.json 02-bootstrap/bootstrap-payload.json; do
    record "base/$path" || exit 1
  done | jq -s 'map(.path |= ltrimstr("base/"))')
  journal=$(record base/journal.json)
  [[ $(jq -er .sha256 <<< "$journal") =~ ^[a-f0-9]{64}$ ]]
  privileged jq -e --argjson target "$target" --argjson source "$source" --argjson recipe "$recipe" \
    --argjson expected "$expected" '
    .schemaVersion == 1 and .operation == "base-build-bootstrap" and .status == "complete" and .vmStarted == false and
    (.result | .target == $target and .recipeSHA256 == $recipe.sha256 and
      .stages == ["base-static","base-bootstrap"] and .bundle == "02-bootstrap/bundle" and
      .baseComplete == false and .vmStarted == false and .runtimeVerified == false and
      .checkpoint.vanilla == $source and .checkpoint.evidence == $expected)' "$work/base/journal.json" >/dev/null
  jq -n --argjson target "$target" --arg revision "$GITHUB_SHA" --arg version "$MISO_VERSION" --arg uuid "$uuid" \
    --arg run "$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT" --slurpfile acceptance "$receipt" \
    --argjson journal "$journal" --argjson recipe "$recipe" --argjson source "$source" \
    --arg receiptSHA "$(shasum -a 256 "$receipt" | awk '{print $1}')" '
    {schemaVersion:1,stage:"base-bootstrap",target:$target,revision:$revision,misoVersion:$version,
     run:$run,workspace:("runs/"+$run+"/build"),baseComplete:false,vmStarted:false,runtimeVerified:false,
     carrier:{path:"builder/share/workspace.sparseimage",work:"work",volumeUUID:$uuid},
     parent:($acceptance[0] | {reference,buildCandidate,acceptanceRun,acceptanceAttempt}),
     parentAcceptanceSHA256:$receiptSHA,importedVanilla:$source,journal:$journal,recipe:$recipe}' \
    > "$evidence/checkpoint.pending.json"
}

bootstrap_checkpoint() {
  local receipt="$config/acceptance-vanilla.json"
  [[ ${IMAGE_BOOTSTRAP_CHECKPOINT:-} == true && ${IMAGE_RELEASE:-false} == false &&
    "$VARIANT" == base && "$TARGET_VARIANT" == base && "$GITHUB_REPOSITORY" == MiniMillionaire/macos-image &&
    "$BUILD_RUNNER_ENVIRONMENT" == self-hosted && "$BUILD_RUNNER_SELECTION" == local &&
    -z ${LOCAL_IPSW_PATH:-} && -z ${XCODE_TOOLS:-} ]]
  case "$IMAGE_PROFILE/$os_build" in 26.6/25G72|26.6.1/25G76) ;; *) return 1 ;; esac
  checkpoint_parent "$receipt"
  [[ -z $(find "$work" -mindepth 1 -maxdepth 1 -print -quit) ]] || {
    printf 'Checkpoint workspace is already in use: %s\n' "$work" >&2; return 1
  }
  printf 'owns_workspace=true\n' >> "$GITHUB_OUTPUT"
  prepare
  [[ $("$miso" --version) == "$MISO_VERSION" ]]
  "$miso" base build --help | grep -F -- '--through-bootstrap' >/dev/null
  printf '{}\n' > "$evidence/anonymous-registry.json"
  [[ $(oras resolve "$repository-vanilla:$publication_tag" --registry-config "$evidence/anonymous-registry.json") == "$PARENT_DIGEST" ]] || {
    printf 'Published Vanilla tag differs from the accepted digest.\n' >&2; return 1
  }
  import_parent
  jq -e --slurpfile accepted "$receipt" '
    .reference == $accepted[0].reference and .run == $accepted[0].buildCandidate and
    .revision == $accepted[0].sourceRevision' "$work/parent-publication.json" >/dev/null
  privileged jq -e --argjson target "$target" --slurpfile accepted "$receipt" \
    --slurpfile identity "$work/parent-identity.json" '
    .target == $target and .published_disk.reference == $accepted[0].reference and
    .published_disk.source_manifest_sha256 == $identity[0].sourceManifest and
    ([.files[] | select(.path == "disk.img") | .bytes] == [$accepted[0].diskShrink.afterBytes])
  ' "$work/vanilla/manifest.json" >/dev/null
  local prepared="$IMAGE_CACHE_ROOT/base-software/$os_build"
  if [[ -e "$prepared" || -L "$prepared" ]]; then
    [[ -d "$prepared" && ! -L "$prepared" && -f "$prepared/preparation.json" ]]
    software --cache "$prepared"
  else
    software
  fi
  checkpoint_with_builder "$receipt"
  jq -r '"Retained stopped " + .target.version + " bootstrap in `" + .workspace +
    "`. Journal SHA-256: `" + .journal.sha256 + "`."' "$evidence/checkpoint.json" >> "$GITHUB_STEP_SUMMARY"
}
