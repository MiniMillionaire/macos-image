#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$root"
source "$root/ci/image-storage.sh"
image_storage_paths
profile="$root/config/miso/$IMAGE_PROFILE/profile.json"
configuration=$(jq -er '.updateProfile | select(test("^[a-z0-9][a-z0-9.-]*[.]env$"))' "$profile")
# shellcheck source=/dev/null
source "$root/config/$configuration"
jq -e --arg version "$MACOS_VERSION" --arg build "$MACOS_BUILD" \
  '.target == {version:$version,build:$build}' "$profile" >/dev/null
[[ "$TARGET_VARIANT" == vanilla || "$TARGET_VARIANT" == base ]] || exit 1
jq -e --arg version "$UPDATE_SOURCE_VERSION" --arg build "$UPDATE_SOURCE_BUILD" \
  '.source == {version:$version,build:$build}' "$root/config/miso/native-update.json" >/dev/null
for command in miso tart packer go; do command -v "$command" >/dev/null; done
miso=$(command -v miso)
work="$IMAGE_BUILD_WORKSPACE"
evidence="$RUNNER_TEMP/offline-evidence/$TARGET_VARIANT"
image_storage_require_directory "$work"
image_storage_require_directory "$IMAGE_CACHE_ROOT/native-parents"
mkdir -p "$work/tart/vms" "$work/images" "$work/bin" "$evidence"
export TART_HOME="$work/tart" TART_NO_AUTO_PRUNE=1 PACKER_CONFIG="$root/config/packer.json"
export GUEST_USERNAME=admin GUEST_PASSWORD=admin EXPECTED_VERSION="$MACOS_VERSION" EXPECTED_BUILD="$MACOS_BUILD"
digest=$UPDATE_VANILLA_DIGEST
if [[ "$TARGET_VARIANT" == base ]]; then digest=$UPDATE_BASE_DIGEST; fi
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
reference="$(jq -er .repository "$profile")-$TARGET_VARIANT@$digest"
snapshot() { stat -f '%i %z %b %.9Fm %.9Fc' "$1/"{disk.img,nvram.bin,config.json}; }
privileged() {
  if [[ -n ${MISO_ROOT_COMMAND:-} ]]; then "$MISO_ROOT_COMMAND" "$@"; else sudo -n "$@"; fi
}
parent=$(/bin/bash "$root/ci/native-parent.sh" "$reference" "$IMAGE_CACHE_ROOT/native-parents" "$work" "$evidence")
snapshot "$parent/vm" > "$evidence/parent-before.txt"
privileged "$miso" bundle configure-system "$parent/vm" --profile "$root/config/miso/native-system.json" \
  --output "$work/parent-policy" > "$evidence/parent-policy.json"
privileged chown -R "$(id -u):$(id -g)" "$work/parent-policy"
mv "$work/parent-policy/vm" "$TART_HOME/vms/candidate"
tart set candidate --cpu "$CPU_COUNT" --memory "$((MEMORY_GB * 1024))"
tart set candidate --disk-size 120 --relocate-recovery
go build -trimpath -o "$work/bin/image-artifact" ./cmd/image-artifact
go build -trimpath -o "$work/bin/setup-assistant" ./cmd/setup-assistant
args=(-var vm_name=candidate -var "source_version=$UPDATE_SOURCE_VERSION" -var "source_build=$UPDATE_SOURCE_BUILD"
  -var "expected_version=$MACOS_VERSION" -var "expected_build=$MACOS_BUILD" -var disk_size_gb=120
  -var guest_username=admin -var guest_password=admin)
case "$UPDATE_METHOD" in
  installer)
    image_storage_require_directory "$IMAGE_CACHE_ROOT/installers"
    installer="$IMAGE_CACHE_ROOT/installers/$INSTALLER_SHA256.pkg"
    "$work/bin/image-artifact" fetch --timeout 14400 --url "$INSTALLER_URL" --output "$installer" \
      --sha256 "$INSTALLER_SHA256" --size "$INSTALLER_SIZE" --ca-file /opt/homebrew/etc/openssl@3/cert.pem
    args+=(-var "installer_archive=$installer" -var "installer_app=/Applications/Install macOS $UPDATE_TITLE.app")
    ;;
  softwareupdate) args+=(-var "update_title=$UPDATE_TITLE") ;;
  *) exit 1 ;;
esac
args+=("$VANILLA_TEMPLATE")
finish() {
  local status=$?
  trap - EXIT
  if ! tart get candidate --format json | jq -e '.State == "stopped" and .Running == false' >/dev/null; then
    tart stop candidate --timeout 30 > "$evidence/stop.log" 2>&1 || status=1
    status=1
  fi
  snapshot "$parent/vm" > "$evidence/parent-after.txt"
  cmp "$evidence/parent-before.txt" "$evidence/parent-after.txt" || status=1
  exit "$status"
}
trap finish EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
packer validate "${args[@]}" > "$evidence/packer-validation.log"
"$work/bin/image-artifact" run --timeout "$UPDATE_TIMEOUT_SECONDS" -- \
  packer build -color=false "${args[@]}" > "$evidence/upgrade.log" 2>&1
privileged python3 "$root/scripts/configure-screen-sharing-policy.py" "$TART_HOME/vms/candidate" \
  > "$evidence/screen-sharing.log"
"$work/bin/image-artifact" run --timeout 2100 -- "$work/bin/setup-assistant" \
  --vm candidate --post-upgrade --initial-wait 60s --key-interval 150ms \
  > "$evidence/setup-assistant.log" 2>&1
"$work/bin/image-artifact" run --timeout 2400 -- /bin/bash \
  "$root/ci/construction/prepare-upgraded.sh" "$work" "$evidence/desktop" "$TARGET_VARIANT"
packer build -color=false -var vm_name=candidate -var guest_username=admin -var guest_password=admin \
  templates/clean-desktop.pkr.hcl > "$evidence/desktop-cleanup.log" 2>&1
privileged env "TART_HOME=$TART_HOME" /bin/bash "$root/scripts/remove-rosetta" candidate "$MACOS_VERSION" "$MACOS_BUILD" \
  > "$evidence/remove-rosetta.log" 2>&1
mkdir "$work/images/$TARGET_VARIANT"
for file in disk.img nvram.bin config.json; do cp -c "$TART_HOME/vms/candidate/$file" "$work/images/$TARGET_VARIANT/$file"; done
privileged /bin/bash "$root/ci/shrink-image.sh" "$work/images/$TARGET_VARIANT" "$evidence/disk-shrink.json"
privileged chown "$(id -u):$(id -g)" "$evidence/disk-shrink.json"
jq -n --arg reference "$reference" --arg method "$UPDATE_METHOD" \
  '{parentReference:$reference,method:$method,vmStarted:true}' > "$evidence/construction.json"
