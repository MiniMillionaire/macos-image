#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$root"
export IMAGE_RELEASE=true
source "$root/ci/image-storage.sh"
source "$root/ci/offline-profile.sh"
image_storage_paths
[[ ${IMAGE_PROFILE:-} =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && "$IMAGE_PROFILE" != *..* ]] || exit 1
[[ ${TARGET_VARIANT:-} == vanilla || ${TARGET_VARIANT:-} == base || ${TARGET_VARIANT:-} == xcode ]] || exit 1
[[ ${XCODE_FLAVOR:-full} == full || ${XCODE_FLAVOR:-full} == slim ]] || exit 1
profile="$root/config/miso/$IMAGE_PROFILE/profile.json"
identity=$(offline_publication "$profile")
work="$IMAGE_BUILD_WORKSPACE"
state="$IMAGE_RELEASE_WORKSPACE"
evidence="$state/evidence/construction/$TARGET_VARIANT"
image_storage_require_directory "$state"
mkdir -p "$state/evidence"
export ACCEPTANCE_WORKSPACE="$IMAGE_ACCEPTANCE_WORKSPACE"
export MACOS_VERSION="$IMAGE_PROFILE" IMAGE_TYPE="$TARGET_VARIANT" VARIANT="$TARGET_VARIANT"
export PUBLICATION_TAG
PUBLICATION_TAG=$(jq -er .tag <<< "$identity")
export IMAGE_PRERELEASE
IMAGE_PRERELEASE=$(jq -r .prerelease <<< "$identity")
if [[ "$TARGET_VARIANT" == xcode ]]; then
  [[ ${XCODE_VERSION:-} =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && "$XCODE_VERSION" != *..* ]] || exit 1
  PUBLICATION_TAG="$PUBLICATION_TAG-xcode$XCODE_VERSION"
  if [[ ! "$XCODE_VERSION" =~ ^[0-9]+([.][0-9]+)*$ ]]; then IMAGE_PRERELEASE=true; fi
fi
export LOCAL_PUBLICATION="release-$GITHUB_RUN_ID${RELEASE_SLOT:+-$RELEASE_SLOT}"
method=$(jq -er 'if .ipsw then "offline" elif .updateProfile then "update" else error("No automated construction route") end' "$profile")
export PARENT_RUN=${PARENT_RUN:-}
export PARENT_DIGEST=${PARENT_DIGEST:-}
stock_xcode=false
if [[ "$TARGET_VARIANT" == xcode && $(jq -r '.baseSecurityProfile // ""' "$profile") == stock-protections-no-screen-recording ]]; then
  [[ -z "$PARENT_RUN" && "$PARENT_DIGEST" =~ ^sha256:[a-f0-9]{64}$ ]] || {
    echo 'Protected Xcode requires the published Base digest and no offline parent run.' >&2
    exit 1
  }
  stock_xcode=true
  unset MISO_ROOT_COMMAND
elif [[ -n "$PARENT_DIGEST" ]]; then
  [[ -n "$PARENT_RUN" && "$PARENT_DIGEST" =~ ^sha256:[a-f0-9]{64}$ ]] || exit 1
fi
if [[ -n "$PARENT_RUN" ]]; then
  [[ "$method" == offline && "$TARGET_VARIANT" != vanilla && "$PARENT_RUN" =~ ^[0-9]+$ ]] || exit 1
fi
recipe=$(jq -nc --arg revision "$GITHUB_SHA" --arg profile "$IMAGE_PROFILE" \
  --arg variant "$TARGET_VARIANT" --arg xcode "${XCODE_VERSION:-}" --arg flavor "${XCODE_FLAVOR:-full}" \
  --arg miso "$MISO_VERSION" --arg parent "$PARENT_RUN" --argjson publish "${RELEASE_PUBLISH:-true}" \
  '{revision:$revision,profile:$profile,variant:$variant,xcode:$xcode,flavor:$flavor,miso:$miso,parent:$parent,publish:$publish}
   + (if env.PARENT_DIGEST == "" then {} else {parentDigest:env.PARENT_DIGEST} end)')
if [[ -e "$state/recipe.json" ]]; then
  [[ ! -L "$state/recipe.json" && $(jq -c . "$state/recipe.json") == "$recipe" ]] || exit 1
else
  printf '%s\n' "$recipe" > "$state/recipe.json.pending"
  mv "$state/recipe.json.pending" "$state/recipe.json"
fi
if [[ -n ${GITHUB_ENV:-} ]]; then
  printf 'RELEASE_EVIDENCE=%s\n' "$state/evidence" >> "$GITHUB_ENV"
fi

snapshot() { stat -f '%i %z %b %.9Fm %.9Fc' "$1/"{disk.img,nvram.bin,config.json}; }
privilege_command=(sudo -n)
if [[ "$stock_xcode" == true ]]; then
  privilege_command=(/usr/bin/env)
elif [[ -n ${MISO_ROOT_COMMAND:-} ]]; then
  privilege_command=("$MISO_ROOT_COMMAND")
fi
privileged() { "${privilege_command[@]}" "$@"; }

require_closed() {
  local directory=$1 disk status opened
  [[ -d "$directory" && ! -L "$directory" ]] || return 1
  privileged hdiutil info -plist | plutil -convert json -o - - | jq -e --arg prefix "$directory/" \
    '[.images[]? | select(."image-path" | startswith($prefix))] | length == 0' >/dev/null
  privileged find "$directory" -name disk.img -type f -print0 > "$state/disks.list"
  while IFS= read -r -d '' disk; do
    status=0
    opened=$(privileged lsof -t "$disk") || status=$?
    [[ "$status" == 1 && -z "$opened" ]] || return 1
  done < "$state/disks.list"
}

stage() {
  local name=$1 status=0 started elapsed
  shift
  started=$SECONDS
  /usr/bin/time -l -p -o "$state/evidence/$name-$GITHUB_RUN_ATTEMPT.resources.txt" "$@" || status=$?
  elapsed=$((SECONDS - started))
  jq -nc --arg stage "$name" --argjson seconds "$elapsed" --argjson code "$status" \
    --arg attempt "$GITHUB_RUN_ATTEMPT" \
    '{stage:$stage,seconds:$seconds,exitCode:$code,attempt:$attempt}' >> "$state/evidence/stages.jsonl"
  return "$status"
}

build() {
  [[ ! -f "$state/completed" && ! -f "$state/retiring" ]] || return 0
  if [[ -f "$state/construction-state.txt" ]]; then
    [[ $(snapshot "$work/images/$TARGET_VARIANT") == "$(cat "$state/construction-state.txt")" ]] || return 1
    /bin/bash "$root/ci/shrink-image.sh" --check "$work/images/$TARGET_VARIANT" "$evidence/disk-shrink.json"
    printf 'Reusing completed construction from this workflow run.\n'
    return
  fi
  stage host-access /bin/bash "$root/ci/check-release-host.sh" "${privilege_command[@]}"
  if [[ -d "$work" ]]; then
    require_closed "$work"
    privileged rm -r "$work"
  fi
  if [[ -d "$RUNNER_TEMP/offline-evidence" || -d "$state/evidence/construction" ]]; then
    local interrupted
    interrupted=$(mktemp -d "$state/evidence/interrupted-construction.XXXXXX")
    if [[ -d "$RUNNER_TEMP/offline-evidence" ]]; then mv "$RUNNER_TEMP/offline-evidence" "$interrupted/runner"; fi
    if [[ -d "$state/evidence/construction" ]]; then mv "$state/evidence/construction" "$interrupted/retained"; fi
  fi
  if [[ "$TARGET_VARIANT" == xcode && -z "$PARENT_RUN" ]] && jq -e .nativeBase "$profile" >/dev/null; then
    stage native-xcode /bin/bash "$root/ci/native-xcode.sh"
  elif [[ "$method" == update ]]; then
    [[ "$TARGET_VARIANT" != xcode ]] || return 1
    stage update /bin/bash "$root/ci/native-update.sh"
  else
    export BUILD_RUNNER_SELECTION=local BUILD_RUNNER_ENVIRONMENT=self-hosted
    if [[ "$TARGET_VARIANT" == xcode ]]; then BUILD_RUNNER_SELECTION=default; fi
    export KEEP_PARENT_IMAGE=false XCODE_TOOLS=''
    if [[ -n "$PARENT_RUN" ]]; then KEEP_PARENT_IMAGE=true; fi
    stage prepare env VARIANT=vanilla /bin/bash "$root/ci/offline-image.sh" prepare
    local operation
    if [[ -n "$PARENT_RUN" ]]; then
      stage parent /bin/bash "$root/ci/offline-image.sh" import
    else
      for operation in download restore export; do
        stage "vanilla-$operation" env VARIANT=vanilla /bin/bash "$root/ci/offline-image.sh" "$operation"
      done
    fi
    if [[ "$TARGET_VARIANT" == base || "$TARGET_VARIANT" == xcode && -z "$PARENT_RUN" ]]; then
      for operation in policy software base export; do
        stage "base-$operation" env VARIANT=base /bin/bash "$root/ci/offline-image.sh" "$operation"
      done
    fi
    if [[ "$TARGET_VARIANT" == xcode ]]; then
      for operation in xcode-inputs xcode export; do
        stage "$operation" env VARIANT=xcode /bin/bash "$root/ci/offline-image.sh" "$operation"
      done
    fi
  fi
  mkdir -p "$evidence"
  cp -R "$RUNNER_TEMP/offline-evidence/$TARGET_VARIANT/." "$evidence/"
  local construction=false components=null
  if [[ "$method" == update ]]; then construction=true; fi
  if [[ "$TARGET_VARIANT" == xcode ]]; then
    construction=true
    components=$(cat "$evidence/native-components/native-components.json")
  fi
  local parent=null
  if [[ "$stock_xcode" == true ]]; then
    parent=$(jq -e -c --arg digest "$PARENT_DIGEST" --arg repository "$(jq -er .repository "$profile")-base" '
      select(.baseSecurityProfile == "stock-protections-no-screen-recording" and
             .parentReference == ($repository + "@" + $digest))' "$evidence/protected-parent.json")
  elif [[ "$TARGET_VARIANT" == base && "$method" == update ]] && jq -e .updateBaseProfile "$profile" >/dev/null; then
    parent=$(jq -n --arg security "$(base_security_profile "$profile")" \
      --arg sha "$(shasum -a 256 "$evidence/construction.json" | awk '{print $1}')" \
      '{baseSecurityProfile:$security,constructionSHA256:$sha}')
  fi
  jq -n --argjson protectedParent "$parent" --argjson target "$(jq .target "$profile")" --arg profile "$IMAGE_PROFILE" \
    --argjson publication "$identity" --arg variant "$TARGET_VARIANT" --arg revision "$GITHUB_SHA" \
    --arg xcode "${XCODE_VERSION:-}" --arg flavor "${XCODE_FLAVOR:-full}" \
    --argjson started "$construction" --argjson components "$components" \
    --slurpfile shrink "$evidence/disk-shrink.json" \
    '{target:$target,profile:$profile,publication:$publication,variant:$variant,revision:$revision,
      vmStarted:$started,runtimeVerified:false,diskShrink:$shrink[0],componentInstallation:$components,
      xcodeVersion:$xcode,xcodeFlavor:$flavor} + ($protectedParent // {})' > "$evidence/publication.json"
  snapshot "$work/images/$TARGET_VARIANT" > "$state/construction-state.txt.pending"
  mv "$state/construction-state.txt.pending" "$state/construction-state.txt"
}

accept() {
  [[ ! -f "$state/completed" && ! -f "$state/retiring" ]] || return 0
  local directory="$HOME/.local/share/macos-image/publications/$LOCAL_PUBLICATION"
  if [[ -f "$directory/acceptance.json" ]]; then
    stage acceptance-reuse /bin/bash "$root/ci/publish-local-image.sh" --check
    return
  fi
  [[ $(snapshot "$work/images/$TARGET_VARIANT") == "$(cat "$state/construction-state.txt")" ]] || return 1
  if [[ -d "$ACCEPTANCE_WORKSPACE" ]]; then
    require_closed "$ACCEPTANCE_WORKSPACE"
    collect
    mv "$state/evidence/acceptance" "$state/evidence/acceptance-failed-$GITHUB_RUN_ATTEMPT"
    rm -r "$ACCEPTANCE_WORKSPACE"
  fi
  stage acceptance-prepare /bin/bash "$root/ci/acceptance/prepare-local.sh" "$work/images/$TARGET_VARIANT" "$evidence"
  stage acceptance /bin/bash "$root/ci/acceptance/run.sh"
  stage acceptance-record /bin/bash "$root/ci/acceptance/record-local.sh"
}

collect() {
  if [[ -d "$RUNNER_TEMP/offline-evidence" ]]; then
    mkdir -p "$state/evidence/construction"
    cp -R "$RUNNER_TEMP/offline-evidence/." "$state/evidence/construction/"
  fi
  local name directory="$HOME/.local/share/macos-image/publications/$LOCAL_PUBLICATION"
  for name in runtime evidence cloud; do
    if [[ -d "$ACCEPTANCE_WORKSPACE/$name" ]]; then
      mkdir -p "$state/evidence/acceptance/$name"
      cp -R "$ACCEPTANCE_WORKSPACE/$name/." "$state/evidence/acceptance/$name/"
    fi
  done
  if [[ -d "$directory" ]]; then
    mkdir -p "$state/evidence/publication"
    find "$directory" -maxdepth 1 -name '*.json' -type f -exec cp '{}' "$state/evidence/publication/" \;
  fi
}

cleanup() {
  [[ ! -f "$state/completed" ]] || return 0
  collect
  local directory="$HOME/.local/share/macos-image/publications/$LOCAL_PUBLICATION"
  if [[ ! -f "$state/retiring" ]]; then
    if [[ ${RELEASE_PUBLISH:-true} == true ]]; then
      [[ -f "$state/published" ]] || return 1
      jq -e '.status == "published" and .anonymousManifestVerified and .anonymousConfigVerified' \
        "$directory/publication.json" >/dev/null
    else
      /bin/bash "$root/ci/publish-local-image.sh" --check
    fi
    touch "$state/retiring"
  fi
  if [[ -d "$ACCEPTANCE_WORKSPACE" ]]; then
    if [[ "$TARGET_VARIANT" == base ]]; then
      printf 'Retaining the accepted Base source for dependent Xcode builds.\n'
      if [[ -d "$ACCEPTANCE_WORKSPACE/tart/vms/acceptance" ]]; then
        require_closed "$ACCEPTANCE_WORKSPACE/tart/vms/acceptance"
        rm -r "$ACCEPTANCE_WORKSPACE/tart/vms/acceptance"
      fi
    else
      require_closed "$ACCEPTANCE_WORKSPACE"
      rm -r "$ACCEPTANCE_WORKSPACE"
    fi
  fi
  if [[ -d "$work" ]]; then
    require_closed "$work"
    privileged rm -r "$work"
  fi
  touch "$state/completed"
  printf 'Completed release; retained receipts and stage timings.\n' >> "$GITHUB_STEP_SUMMARY"
}

publish() {
  [[ ! -f "$state/completed" && ! -f "$state/retiring" ]] || return 0
  stage publication /bin/bash "$root/ci/publish-local-image.sh"
  stage aliases /bin/bash "$root/ci/publish-image-aliases.sh"
  touch "$state/published"
}

case ${1:?Operation required} in
  build) build ;;
  accept) accept ;;
  publish) publish ;;
  collect) collect ;;
  cleanup) cleanup ;;
  *) exit 2 ;;
esac
