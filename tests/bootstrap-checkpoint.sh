#!/bin/bash
set -euo pipefail
project=$(cd "$(dirname "$0")/.." && pwd -P)
if [[ ${1:-} != run ]]; then
  fixture=$(mktemp -d)
  trap 'rm -rf "$fixture"' EXIT
  for profile in 26.6 26.6.1; do
    bash "$0" run "$fixture/$profile" "$profile" success
  done
  for failure in wrong-tag wrong-ancestry wrong-import wrong-parent wrong-recipe changed-evidence wrong-stage; do
    if bash "$0" run "$fixture/$failure" 26.6 "$failure"; then
      printf 'Unexpected checkpoint for %s\n' "$failure" >&2; exit 1
    fi
    [[ ! -e "$fixture/$failure/build/checkpoint.json" ]]
  done
  printf '%s\n' 'Verified stopped bootstrap routing, immutable parents, evidence and recipe binding.'
  exit 0
fi

fixture=$2
IMAGE_PROFILE=$3
export FAILURE=$4
IMAGE_CACHE_ROOT="$fixture/cache"
work="$fixture/build"
evidence="$fixture/evidence"
root="$fixture/project"
config="$project/config/miso/$IMAGE_PROFILE"
profile="$config/profile.json"
miso="$fixture/bin/miso"
target=$(jq -c .target "$profile")
os_build=$(jq -r .build <<< "$target")
repository=$(jq -r .repository "$profile")
publication_tag=$IMAGE_PROFILE
GITHUB_REPOSITORY=MiniMillionaire/macos-image
GITHUB_RUN_ID=456
GITHUB_RUN_ATTEMPT=1
GITHUB_SHA=0123456789abcdef0123456789abcdef01234567
GITHUB_STEP_SUMMARY="$fixture/summary"
GITHUB_OUTPUT="$fixture/output"
IMAGE_BOOTSTRAP_CHECKPOINT=true
BUILD_RUNNER_ENVIRONMENT=self-hosted
BUILD_RUNNER_SELECTION=local
MISO_ROOT_COMMAND=/usr/bin/true
MISO_VERSION=0.5.27
VARIANT=base
TARGET_VARIANT=base
mkdir -p "$work" "$evidence" "$root/ci/acceptance" "$fixture/bin"
cp "$project/ci/acceptance/two-boot.jq" "$root/ci/acceptance/"
cp "$project/ci/disk-shrink.jq" "$root/ci/"
printf '#!/bin/bash\nexit 0\n' > "$root/ci/check-release-host.sh"
cat > "$miso" <<'MISO'
#!/bin/bash
set -euo pipefail
if [[ "$*" == --version ]]; then echo 0.5.27; exit; fi
if [[ "$*" == 'base build --help' ]]; then echo --through-bootstrap; exit; fi
[[ "$*" == "base build --source $WORK/vanilla --recipe $WORK/recipe.json --inputs $WORK --output $WORK/base --through-bootstrap" ]]
source "$FUNCTIONS"
privileged() { "$@"; }
work=$WORK
files=()
for path in 01-static/journal.json 01-static/bundle/manifest.json 02-bootstrap/journal.json \
  02-bootstrap/bundle/manifest.json 02-bootstrap/bootstrap-payload.json; do
  mkdir -p "$work/base/${path%/*}"
  printf '%s\n' "$path" > "$work/base/$path"
  files+=("$(record "base/$path" | jq '.path |= ltrimstr("base/")')")
done
jq -n --argjson target "$TARGET" --argjson recipe "$(record recipe.json)" \
  --argjson parent "$(record vanilla/manifest.json | jq '.path = "manifest.json"')" \
  --argjson evidence "$(printf '%s\n' "${files[@]}" | jq -s .)" \
  '{schemaVersion:1,operation:"base-build-bootstrap",status:"complete",vmStarted:false,result:{
    target:$target,recipeSHA256:$recipe.sha256,stages:["base-static","base-bootstrap"],bundle:"02-bootstrap/bundle",
    baseComplete:false,vmStarted:false,runtimeVerified:false,checkpoint:{vanilla:$parent,evidence:$evidence}}}' \
    > "$work/base/journal.json"
case "$FAILURE" in
  wrong-recipe) echo changed >> "$work/recipe.json" ;;
  wrong-parent) echo changed >> "$work/vanilla/manifest.json" ;;
  changed-evidence) echo changed >> "$work/base/01-static/journal.json" ;;
  wrong-stage)
    jq '.result.stages += ["base-security"]' "$work/base/journal.json" > "$work/extra-stage"
    mv "$work/extra-stage" "$work/base/journal.json" ;;
esac
MISO
chmod 755 "$miso"
export WORK="$work" TARGET="$target" FUNCTIONS="$fixture/record.sh"
sed -n '/^record() {/,/^}/p' "$project/ci/base-recipe.sh" > "$FUNCTIONS"
source "$FUNCTIONS"
source "$project/ci/offline-profile.sh"
source "$project/ci/bootstrap-checkpoint.sh"
privileged() { "$@"; }
prepare() { echo prepare >> "$fixture/stages"; }
oras() {
  [[ "$*" == "resolve $repository-vanilla:$publication_tag --registry-config $evidence/anonymous-registry.json" ]]
  if [[ "$FAILURE" == wrong-tag ]]; then echo different; else echo "$PARENT_DIGEST"; fi
}
import_parent() {
  echo import >> "$fixture/stages"
  jq '{reference,run:.buildCandidate,revision:.sourceRevision}' "$config/acceptance-vanilla.json" > "$work/parent-publication.json"
  if [[ "$FAILURE" == wrong-ancestry ]]; then
    jq '.run = "987-1"' "$work/parent-publication.json" > "$work/wrong"
    mv "$work/wrong" "$work/parent-publication.json"
  fi
  mkdir "$work/vanilla"
  printf '{"sourceManifest":"test-manifest"}\n' > "$work/parent-identity.json"
  jq '{target, published_disk:{reference,source_manifest_sha256:"test-manifest"},
       files:[{path:"disk.img",bytes:.diskShrink.afterBytes}]}' "$config/acceptance-vanilla.json" > "$work/vanilla/manifest.json"
  if [[ "$FAILURE" == wrong-import ]]; then
    jq '.published_disk.source_manifest_sha256 = "different"' "$work/vanilla/manifest.json" > "$work/wrong"
    mv "$work/wrong" "$work/vanilla/manifest.json"
  fi
}
policy() { echo policy >> "$fixture/stages"; }
software() {
  if [[ "$os_build" == 25G76 ]]; then
    [[ "$#" == 2 && "$1" == --cache && "$2" == "$IMAGE_CACHE_ROOT/base-software/$os_build" ]]
  else
    [[ "$#" == 0 ]]
  fi
  echo software >> "$fixture/stages"
}
base_recipe() { echo recipe >> "$fixture/stages"; jq -n --argjson target "$target" '{target:$target}' > "$work/recipe.json"; }
require_detached() { echo detached >> "$fixture/stages"; }
if [[ "$FAILURE" == success ]]; then
  checkpoint_parent "$config/acceptance-vanilla.json"
  [[ $(checkpoint_space_kib) == 93323264 ]]
  digest=${PARENT_DIGEST#sha256:}
  carrier="$IMAGE_CACHE_ROOT/bootstrap-carriers/$digest"
  parent="$IMAGE_CACHE_ROOT/offline-parents/sha256-$digest-0"
  mkdir -p "$carrier" "$parent/bundle" "$IMAGE_CACHE_ROOT/base-software/$os_build"
  touch "$carrier/workspace.sparseimage" "$parent/bundle/disk.img" "$parent/bundle/manifest.json" "$IMAGE_CACHE_ROOT/base-software/$os_build/preparation.json"
  jq '{reference}' "$config/acceptance-vanilla.json" > "$parent/identity.json"
  jq --arg state "$(stat -f '%i %z %b %.9Fm %.9Fc' "$carrier/workspace.sparseimage")" \
    --arg manifest "$(shasum -a 256 "$parent/bundle/manifest.json" | awk '{print $1}')" \
    '{reference,state:$state,importedManifestSHA256:$manifest}' "$parent/identity.json" > "$carrier/identity.json"
  [[ $(checkpoint_space_kib) == 16777216 ]]
  echo changed > "$carrier/workspace.sparseimage"
  [[ $(checkpoint_space_kib) == 93323264 ]]
  rm -r "$IMAGE_CACHE_ROOT"
fi
if [[ "$os_build" == 25G76 ]]; then
  mkdir -p "$IMAGE_CACHE_ROOT/base-software/$os_build"
  touch "$IMAGE_CACHE_ROOT/base-software/$os_build/preparation.json"
fi
checkpoint_with_builder() {
  policy
  base_recipe
  privileged "$miso" base build --source "$work/vanilla" --recipe "$work/recipe.json" \
    --inputs "$work" --output "$work/base" --through-bootstrap
  checkpoint_handoff "$1" "877C903F-EF1E-428A-A63B-5A0D680AACDF"
  require_detached
  mv "$evidence/checkpoint.pending.json" "$evidence/checkpoint.json"
  cp "$evidence/checkpoint.json" "$work/checkpoint.json"
}
bootstrap_checkpoint
[[ $(paste -sd ',' "$fixture/stages") == prepare,import,software,policy,recipe,detached ]]
cmp "$work/checkpoint.json" "$evidence/checkpoint.json"
jq -e --argjson target "$target" --arg digest "$PARENT_DIGEST" --argjson journal "$(record base/journal.json)" \
  '.target == $target and .workspace == "runs/456-1/build" and .journal == $journal and .carrier.work == "work" and .carrier.path == "builder/share/workspace.sparseimage" and
   (.parent.reference | endswith("@" + $digest)) and .baseComplete == false and .vmStarted == false' \
  "$work/checkpoint.json" >/dev/null
