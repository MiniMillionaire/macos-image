#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$root"
source "$root/ci/image-storage.sh"
source "$root/ci/offline-profile.sh"
image_storage_paths
profile="$root/config/miso/$IMAGE_PROFILE/profile.json"
if [[ "$TARGET_VARIANT" == base ]] && jq -e '.baseConstruction == "accepted-software-layer"' "$profile" >/dev/null; then
  image_storage_require_directory "$IMAGE_BUILD_WORKSPACE"
  image_storage_require_directory "$IMAGE_CACHE_ROOT/native-parents"
  exec /usr/bin/python3 "$root/ci/native-base-software.py" "$profile" "$IMAGE_BUILD_WORKSPACE" "$IMAGE_CACHE_ROOT/native-parents"
fi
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
export NATIVE_UPDATE_PRESERVE_TOOLS=false
if [[ "$TARGET_VARIANT" == base ]] && jq -e .updateBaseProfile "$profile" >/dev/null; then
  parent_profile=$(jq -er '.updateBaseProfile | select(test("^[0-9]+[.][0-9]+([.][0-9]+)?$"))' "$profile")
  parent_profile="$root/config/miso/$parent_profile/profile.json"
  [[ $(base_security_profile "$parent_profile") == stock-protections-no-screen-recording &&
     $(native_base_reference "$parent_profile") == "$reference" ]] || exit 1
  UPDATE_SOURCE_VERSION=$(jq -er .target.version "$parent_profile")
  UPDATE_SOURCE_BUILD=$(jq -er .target.build "$parent_profile")
  jq -e --slurpfile parent "$parent_profile" '
    .repository == $parent[0].repository and
    (.target.version | split(".") | map(tonumber)) > ($parent[0].target.version | split(".") | map(tonumber))
  ' "$profile" >/dev/null
  NATIVE_UPDATE_PRESERVE_TOOLS=true
  oras manifest fetch-config "$reference" > "$evidence/parent-configuration.json"
fi
snapshot() { stat -f '%i %z %b %.9Fm %.9Fc' "$1/"{disk.img,nvram.bin,config.json}; }
privileged() {
  if [[ -n ${MISO_ROOT_COMMAND:-} ]]; then "$MISO_ROOT_COMMAND" "$@"; else sudo -n "$@"; fi
}
parent=$(/bin/bash "$root/ci/native-parent.sh" "$reference" "$IMAGE_CACHE_ROOT/native-parents" "$work" "$evidence")
snapshot "$parent/vm" > "$evidence/parent-before.txt"
if [[ "$NATIVE_UPDATE_PRESERVE_TOOLS" == true ]]; then
  mkdir "$TART_HOME/vms/candidate"
  for file in disk.img nvram.bin config.json; do cp -c "$parent/vm/$file" "$TART_HOME/vms/candidate/$file"; done
else
  privileged "$miso" bundle configure-system "$parent/vm" --profile "$root/config/miso/native-system.json" \
    --output "$work/parent-policy" > "$evidence/parent-policy.json"
  privileged chown -R "$(id -u):$(id -g)" "$work/parent-policy"
  mv "$work/parent-policy/vm" "$TART_HOME/vms/candidate"
fi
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
    if [[ -f "$installer.state" ]]; then
      [[ -f "$installer" && ! -L "$installer" && ! -L "$installer.state" &&
         $(stat -f %z "$installer") == "$INSTALLER_SIZE" &&
         $(stat -f '%i %z %.9Fm %.9Fc' "$installer") == "$(cat "$installer.state")" ]] || exit 1
    else
      "$work/bin/image-artifact" fetch --timeout 14400 --url "$INSTALLER_URL" --output "$installer" \
        --sha256 "$INSTALLER_SHA256" --size "$INSTALLER_SIZE" --ca-file /opt/homebrew/etc/openssl@3/cert.pem
      stat -f '%i %z %.9Fm %.9Fc' "$installer" > "$installer.state.pending"
      mv "$installer.state.pending" "$installer.state"
    fi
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
if [[ "$NATIVE_UPDATE_PRESERVE_TOOLS" == true ]]; then
  /bin/bash "$root/ci/native-finalize.sh" "$IMAGE_PROFILE" "$TART_HOME/vms/candidate" \
    "$evidence/native-finalization.json" > "$evidence/native-finalization.log"
else
  privileged python3 "$root/scripts/configure-screen-sharing-policy.py" "$TART_HOME/vms/candidate" \
    > "$evidence/screen-sharing.log"
fi
"$work/bin/image-artifact" run --timeout 2100 -- "$work/bin/setup-assistant" \
  --vm candidate --post-upgrade --initial-wait 60s --key-interval 150ms \
  > "$evidence/setup-assistant.log" 2>&1
"$work/bin/image-artifact" run --timeout 2400 -- /bin/bash \
  "$root/ci/construction/prepare-upgraded.sh" "$work" "$evidence/desktop" "$TARGET_VARIANT"
packer build -color=false -var vm_name=candidate -var guest_username=admin -var guest_password=admin \
  templates/clean-desktop.pkr.hcl > "$evidence/desktop-cleanup.log" 2>&1
if [[ "$NATIVE_UPDATE_PRESERVE_TOOLS" != true ]]; then
  privileged env "TART_HOME=$TART_HOME" /bin/bash "$root/scripts/remove-rosetta" candidate "$MACOS_VERSION" "$MACOS_BUILD" \
    > "$evidence/remove-rosetta.log" 2>&1
fi
mkdir "$work/images/$TARGET_VARIANT"
for file in disk.img nvram.bin config.json; do cp -c "$TART_HOME/vms/candidate/$file" "$work/images/$TARGET_VARIANT/$file"; done
parent_config=null
certificate_trust=null
if [[ "$NATIVE_UPDATE_PRESERVE_TOOLS" == true ]]; then
  /bin/bash "$root/ci/shrink-isolated-image.sh" "$IMAGE_PROFILE" "$work/images/$TARGET_VARIANT" "$evidence/disk-shrink.json"
  cp "$evidence/desktop/trust.json" "$evidence/native-certificate-trust.json"
  parent_config=$(shasum -a 256 "$evidence/parent-configuration.json" | awk '{print $1}')
  certificate_trust=$(shasum -a 256 "$evidence/native-certificate-trust.json" | awk '{print $1}')
else
  privileged /bin/bash "$root/ci/shrink-image.sh" "$work/images/$TARGET_VARIANT" "$evidence/disk-shrink.json"
  privileged chown "$(id -u):$(id -g)" "$evidence/disk-shrink.json"
fi
tart get candidate --format json | jq -e '.State == "stopped" and .Running == false' >/dev/null
snapshot "$parent/vm" > "$evidence/parent-after.txt"
cmp "$evidence/parent-before.txt" "$evidence/parent-after.txt"
jq -n --arg reference "$reference" --arg method "$UPDATE_METHOD" \
  --arg version "$UPDATE_SOURCE_VERSION" --arg build "$UPDATE_SOURCE_BUILD" \
  --argjson preserved "$NATIVE_UPDATE_PRESERVE_TOOLS" --arg variant "$TARGET_VARIANT" \
  --argjson target "$(jq .target "$profile")" --arg parentConfig "$parent_config" \
  --arg trust "$certificate_trust" \
  '{schemaVersion:1,target:$target,variant:$variant,stage:"native-upgrade",
    parentReference:$reference,parentTarget:{version:$version,build:$build},parentUnchanged:true,
    method:$method,vmStarted:true,finalStopped:true,preservedBaseTools:$preserved} +
    (if $preserved then {baseSecurityProfile:"stock-protections-no-screen-recording",
      parentConfigurationSHA256:$parentConfig,certificateTrustSHA256:$trust} else {} end)' \
  > "$evidence/construction.json"
