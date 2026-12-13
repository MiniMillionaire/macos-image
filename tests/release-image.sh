#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
fixture=$(cd "$(mktemp -d)" && pwd -P)
trap 'rm -rf "$fixture"' EXIT
mkdir -p "$fixture/ci/acceptance" "$fixture/config/miso/test" "$fixture/bin" "$fixture/home" "$fixture/temp"
cp "$root/ci/"{release-image.sh,image-storage.sh,offline-profile.sh,check-release-host.sh} "$fixture/ci/"
export FIXTURE="$fixture" HOME="$fixture/home" RUNNER_TEMP="$fixture/temp" PATH="$fixture/bin:$PATH"
export IMAGE_PROFILE=test TARGET_VARIANT=base XCODE_FLAVOR=full XCODE_VERSION=''
export GITHUB_RUN_ID=123 GITHUB_RUN_ATTEMPT=1 GITHUB_SHA=revision-one MISO_VERSION=0.5.20
export GITHUB_STEP_SUMMARY="$fixture/summary" MISO_ROOT_COMMAND="$fixture/bin/privileged" RELEASE_PUBLISH=true
unset IMAGE_STORAGE_DIRECTORY PARENT_RUN PARENT_DIGEST GITHUB_ENV
printf '%s\n' '{"target":{"version":"27.2.1","build":"26B131"},"ipsw":"fixture","repository":"ghcr.io/minimillionaire/test"}' > "$fixture/config/miso/test/profile.json"
cat > "$fixture/ci/offline-image.sh" <<'SCRIPT'
#!/bin/bash
set -euo pipefail
source "$(dirname "$0")/image-storage.sh"
image_storage_paths
printf '%s %s\n' "$VARIANT" "$1" >> "$FIXTURE/operations"
[[ "${FAIL_STAGE:-}" != "$1" ]] || exit 42
if [[ "$1" == prepare ]]; then
  [[ "$BUILD_RUNNER_ENVIRONMENT" == self-hosted ]] || exit 1
  if [[ "$TARGET_VARIANT" == xcode ]]; then [[ "$BUILD_RUNNER_SELECTION" == default ]] || exit 1; fi
fi
if [[ "$1" == export ]]; then
  directory="$IMAGE_BUILD_WORKSPACE/images/$VARIANT"
  mkdir -p "$directory" "$RUNNER_TEMP/offline-evidence/$VARIANT/native-components"
  for name in disk.img nvram.bin config.json; do printf '%s\n' "$name" > "$directory/$name"; done
  printf '{}\n' > "$RUNNER_TEMP/offline-evidence/$VARIANT/disk-shrink.json"
  printf '{}\n' > "$RUNNER_TEMP/offline-evidence/$VARIANT/native-components/native-components.json"
fi
SCRIPT
cat > "$fixture/ci/shrink-image.sh" <<'SCRIPT'
#!/bin/bash
set -euo pipefail
[[ "$1" == --check && -f "$2/disk.img" && -f "$3" ]] || exit 1
SCRIPT
cat > "$fixture/ci/acceptance/prepare-local.sh" <<'SCRIPT'
#!/bin/bash
set -euo pipefail
mkdir -p "$ACCEPTANCE_WORKSPACE/tart/vms/source" "$ACCEPTANCE_WORKSPACE/tart/vms/acceptance" "$ACCEPTANCE_WORKSPACE/runtime"
cp "$1/"* "$ACCEPTANCE_WORKSPACE/tart/vms/source/"
cp "$1/disk.img" "$ACCEPTANCE_WORKSPACE/tart/vms/acceptance/"
printf 'prepare-acceptance\n' >> "$FIXTURE/operations"
SCRIPT
cat > "$fixture/ci/acceptance/run.sh" <<'SCRIPT'
#!/bin/bash
set -euo pipefail
printf 'acceptance\n' >> "$FIXTURE/operations"
printf 'runtime evidence\n' > "$ACCEPTANCE_WORKSPACE/runtime/log.txt"
[[ ${FAIL_ACCEPTANCE:-false} == false ]] || exit 1
SCRIPT
cat > "$fixture/ci/acceptance/record-local.sh" <<'SCRIPT'
#!/bin/bash
set -euo pipefail
directory="$HOME/.local/share/macos-image/publications/$LOCAL_PUBLICATION"
mkdir -p "$directory"
jq -n --argjson prerelease "$IMAGE_PRERELEASE" --arg tag "$PUBLICATION_TAG" '{prerelease:$prerelease,customTag:$tag}' > "$directory/acceptance.json"
SCRIPT
cat > "$fixture/ci/publish-local-image.sh" <<'SCRIPT'
#!/bin/bash
set -euo pipefail
directory="$HOME/.local/share/macos-image/publications/$LOCAL_PUBLICATION"
[[ -f "$directory/acceptance.json" ]] || exit 1
[[ "${1:-}" != --check ]] || exit 0
printf 'publish\n' >> "$FIXTURE/operations"
[[ ${FAIL_PUBLISH:-false} == false ]] || exit 1
printf '{"status":"published","anonymousManifestVerified":true,"anonymousConfigVerified":true}\n' > "$directory/publication.json"
SCRIPT
cat > "$fixture/ci/publish-image-aliases.sh" <<'SCRIPT'
#!/bin/bash
printf 'aliases\n' >> "$FIXTURE/operations"
SCRIPT
cat > "$fixture/bin/hdiutil" <<'SCRIPT'
#!/bin/bash
[[ ${FAIL_MOUNT_INSPECTION:-false} == false ]] || exit 1
jq -n --arg path "${MOUNTED_DISK:-}" \
  '{images: (if $path == "" then [] else [{"image-path":$path}] end)}' | plutil -convert xml1 -o - -
SCRIPT
cat > "$fixture/bin/lsof" <<'SCRIPT'
#!/bin/bash
if [[ ${REQUIRE_PRIVILEGED_INSPECTION:-false} == true && "$2" == */build/* && ${PRIVILEGED_INSPECTION:-false} != true ]]; then exit 13; fi
if [[ ${OPEN_DISK:-false} == true ]]; then printf '123\n'; exit 0; fi
if [[ ${OPEN_BUILD_DISK:-false} == true && "$2" == */build/* ]]; then printf '123\n'; exit 0; fi
exit 1
SCRIPT
cat > "$fixture/bin/privileged" <<'SCRIPT'
#!/bin/bash
export PRIVILEGED_INSPECTION=true
exec "$@"
SCRIPT
cat > "$fixture/bin/find" <<'SCRIPT'
#!/bin/bash
if [[ ${REQUIRE_PRIVILEGED_INSPECTION:-false} == true && "$1" == */build && ${PRIVILEGED_INSPECTION:-false} != true ]]; then exit 13; fi
exec /usr/bin/find "$@"
SCRIPT
chmod +x "$fixture/bin/"*
release() { /bin/bash "$fixture/ci/release-image.sh" "$@"; }
reject() { if release "$@" > "$fixture/rejected.log" 2>&1; then cat "$fixture/rejected.log" >&2; printf 'Unexpected success: %s\n' "$*" >&2; exit 1; fi; }
state="$HOME/.local/share/macos-image/releases/$GITHUB_RUN_ID"
mkdir -p "$state/build"
touch "$state/build/retained-input"
export FAIL_MOUNT_INSPECTION=true
reject build
grep -Fq 'could not inspect disk images noninteractively' "$fixture/rejected.log"
[[ -f "$state/build/retained-input" && ! -e "$fixture/operations" ]]
jq -se 'length == 1 and .[0].stage == "host-access" and .[0].exitCode != 0' "$state/evidence/stages.jsonl" >/dev/null
unset FAIL_MOUNT_INSPECTION
export FAIL_STAGE=restore
reject build
[[ ! -e "$state/construction-state.txt" ]] || exit 1
[[ $(jq -s '[.[] | select(.exitCode == 42)] | length' "$state/evidence/stages.jsonl") == 1 ]] || exit 1
unset FAIL_STAGE
release build
[[ $(tail -4 "$fixture/operations") == $'base policy\nbase software\nbase base\nbase export' ]] || exit 1
count=$(wc -l < "$fixture/operations")
release build
[[ $(wc -l < "$fixture/operations") == "$count" ]] || exit 1
cp "$state/build/images/base/config.json" "$fixture/original-config"
printf 'changed\n' >> "$state/build/images/base/config.json"
reject build
rm "$state/construction-state.txt"
export REQUIRE_PRIVILEGED_INSPECTION=true
release build
export GITHUB_SHA=revision-two
reject build
export GITHUB_SHA=revision-one
export FAIL_ACCEPTANCE=true
reject accept
[[ ! -e "$HOME/.local/share/macos-image/publications/release-123/acceptance.json" ]] || exit 1
unset FAIL_ACCEPTANCE
export GITHUB_RUN_ATTEMPT=2
release accept
[[ -f "$state/evidence/acceptance-failed-2/runtime/log.txt" ]] || exit 1
count=$(wc -l < "$fixture/operations")
release accept
[[ $(wc -l < "$fixture/operations") == "$count" ]] || exit 1
export FAIL_PUBLISH=true
reject publish
[[ -f "$state/acceptance/tart/vms/source/disk.img" ]] || exit 1
unset FAIL_PUBLISH
release publish
export MOUNTED_DISK="$state/acceptance/tart/vms/acceptance/disk.img"
reject cleanup
[[ -f "$MOUNTED_DISK" && -d "$state/build" ]] || exit 1
unset MOUNTED_DISK
export FAIL_MOUNT_INSPECTION=true
reject cleanup
[[ -f "$state/acceptance/tart/vms/acceptance/disk.img" && -d "$state/build" ]] || exit 1
unset FAIL_MOUNT_INSPECTION
export OPEN_DISK=true
reject cleanup
[[ -f "$state/acceptance/tart/vms/source/disk.img" && -d "$state/build" ]] || exit 1
unset OPEN_DISK
release cleanup
[[ -f "$state/acceptance/tart/vms/source/disk.img" && ! -d "$state/build" && -f "$state/completed" ]] || exit 1
count=$(wc -l < "$fixture/operations")
release build
release accept
release publish
release cleanup
[[ $(wc -l < "$fixture/operations") == "$count" ]] || exit 1
export GITHUB_RUN_ID=456 TARGET_VARIANT=xcode XCODE_VERSION=27.2-rc XCODE_FLAVOR=slim
release build
release accept
jq -e '.prerelease == true and .customTag == "27.2.1-xcode27.2-rc"' \
  "$HOME/.local/share/macos-image/publications/release-456/acceptance.json" >/dev/null
release publish
export OPEN_BUILD_DISK=true
reject cleanup
state="$HOME/.local/share/macos-image/releases/456"
[[ -f "$state/retiring" && ! -d "$state/acceptance" && -d "$state/build" ]] || exit 1
count=$(wc -l < "$fixture/operations")
release build
release accept
release publish
[[ $(wc -l < "$fixture/operations") == "$count" ]] || exit 1
unset OPEN_BUILD_DISK
release cleanup
[[ -f "$state/completed" && ! -d "$state/build" ]] || exit 1
export GITHUB_RUN_ID=789 PARENT_RUN=321
: > "$fixture/operations"
release build
[[ $(cat "$fixture/operations") == $'vanilla prepare\nxcode import\nxcode xcode-inputs\nxcode xcode\nxcode export' ]] || exit 1
export PARENT_RUN=322
reject build
export GITHUB_RUN_ID=790 TARGET_VARIANT=base PARENT_RUN=321
export PARENT_DIGEST=sha256:$(printf '%064d' 1)
: > "$fixture/operations"
release build
[[ $(cat "$fixture/operations") == $'vanilla prepare\nbase import\nbase policy\nbase software\nbase base\nbase export' ]] || exit 1
export PARENT_DIGEST=sha256:$(printf '%064d' 2)
reject build
unset PARENT_DIGEST
reject build
export GITHUB_RUN_ID=792 PARENT_DIGEST=invalid
reject build
export PARENT_RUN='' PARENT_DIGEST=sha256:$(printf '%064d' 1)
reject build
unset PARENT_DIGEST
export PARENT_RUN=321
export GITHUB_RUN_ID=791 TARGET_VARIANT=vanilla
reject build
export GITHUB_RUN_ID=793 TARGET_VARIANT=xcode XCODE_VERSION=27.2 XCODE_FLAVOR=slim
unset REQUIRE_PRIVILEGED_INSPECTION
profile="$fixture/config/miso/test/profile.json"
jq '.nativeBase = "ghcr.io/minimillionaire/test-base:26.6" |
  .baseSecurityProfile = "stock-protections-no-screen-recording"' "$profile" > "$profile.tmp"
mv "$profile.tmp" "$profile"
export PARENT_DIGEST=sha256:$(printf '%064d' 3)
reject build
unset PARENT_RUN PARENT_DIGEST
reject build
export PARENT_DIGEST=sha256:$(printf '%064d' 3)
cat > "$fixture/ci/native-xcode.sh" <<'SCRIPT'
#!/bin/bash
set -eu
[[ -z ${MISO_ROOT_COMMAND:-} ]]
/bin/bash "$FIXTURE/ci/offline-image.sh" export
jq -n --arg digest "${FIXTURE_PARENT_DIGEST:-$PARENT_DIGEST}" '
  {baseSecurityProfile:"stock-protections-no-screen-recording",
   parentReference:("ghcr.io/minimillionaire/test-base@" + $digest)}' \
  > "$RUNNER_TEMP/offline-evidence/xcode/protected-parent.json"
SCRIPT
export FIXTURE_PARENT_DIGEST=sha256:$(printf '%064d' 4)
reject build
unset FIXTURE_PARENT_DIGEST
release build
stock_receipt="$HOME/.local/share/macos-image/releases/$GITHUB_RUN_ID/evidence/construction/xcode/publication.json"
jq -e --arg digest "$PARENT_DIGEST" '.vmStarted and
  .baseSecurityProfile == "stock-protections-no-screen-recording" and
  .parentReference == ("ghcr.io/minimillionaire/test-base@" + $digest)' "$stock_receipt" >/dev/null
printf 'PASS: failures stop, completed stages resume, changed inputs reject, active disks survive cleanup, pinned parents skip redundant construction, and RC publication stays prerelease.\n'
