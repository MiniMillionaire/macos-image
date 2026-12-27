#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$root"
source "$root/ci/image-storage.sh"
source "$root/ci/offline-profile.sh"
image_storage_paths
work="$IMAGE_BUILD_WORKSPACE"
evidence="$RUNNER_TEMP/offline-evidence/xcode"
configuration="$root/config/miso/$IMAGE_PROFILE"
miso=$(command -v miso)
reference=$(native_base_reference "$configuration/profile.json")
security_profile=$(jq -r '.baseSecurityProfile // ""' "$configuration/profile.json")
stock=false
if [[ "$security_profile" == stock-protections-no-screen-recording ]]; then
  [[ ${PARENT_DIGEST:-} =~ ^sha256:[0-9a-f]{64}$ && "${reference##*@}" == "$PARENT_DIGEST" ]]
  stock=true
fi
image_storage_require_directory "$work"
image_storage_require_directory "$IMAGE_CACHE_ROOT/native-parents"
mkdir -p "$work/bin" "$work/images" "$work/tart/vms" "$evidence"
snapshot() { stat -f '%i %z %b %.9Fm %.9Fc' "$1/"{disk.img,nvram.bin,config.json}; }
privileged() {
  if [[ -n ${MISO_ROOT_COMMAND:-} ]]; then "$MISO_ROOT_COMMAND" "$@"; else sudo -n "$@"; fi
}
export TART_HOME="$work/tart" TART_NO_AUTO_PRUNE=1 PACKER_CONFIG="$root/config/packer.json"
export NATIVE_XCODE_CONSTRUCTION=true
xcode_defaults "$miso" "$configuration/xcode-$XCODE_VERSION.json" "$XCODE_FLAVOR" > "$evidence/xcode-$XCODE_VERSION.json"
xcode="$evidence/xcode-$XCODE_VERSION.json"
jq --argjson platforms "$(jq .platforms "$xcode")" \
  '.runtimes |= map(select(.platform as $platform | $platforms | index($platform)))' \
  "$configuration/xcode-$XCODE_VERSION-inputs.json" > "$evidence/xcode-$XCODE_VERSION-inputs.json"
requirements="$evidence/xcode-$XCODE_VERSION-inputs.json"
validate_xcode_requirements "$xcode" "$requirements"
filename=$(jq -er '.archive.path | select(test("^Xcode_[a-zA-Z0-9._-]+[.]xip$"))' "$requirements")
digest=$(jq -er '.archive.sha256 | select(test("^[0-9a-f]{64}$"))' "$requirements")
bytes=$(jq -er '.archive.bytes | select(type == "number" and . > 0 and . == floor)' "$requirements")
parent=$(/bin/bash "$root/ci/native-parent.sh" "$reference" "$IMAGE_CACHE_ROOT/native-parents" "$work" "$evidence")
snapshot "$parent/vm" > "$evidence/parent-before.txt"
if [[ "$stock" == true ]]; then
  /bin/bash "$root/ci/prepare-protected-xcode.sh" "$IMAGE_PROFILE" "$XCODE_FLAVOR" "$parent/vm" \
    "$work/tart/vms/candidate" "$xcode" "$evidence"
  jq -n --arg profile "$security_profile" --arg reference "$reference" \
    '{baseSecurityProfile:$profile,parentReference:$reference}' > "$evidence/protected-parent.json"
else
  privileged "$miso" bundle configure-system "$parent/vm" --profile "$root/config/miso/native-system.json" \
    --output "$work/parent-policy" > "$evidence/parent-policy.json"
  privileged chown -R "$(id -u):$(id -g)" "$work/parent-policy"
  mv "$work/parent-policy/vm" "$work/tart/vms/candidate"
fi
image_storage_require_directory "$IMAGE_CACHE_ROOT/xcode-archives"
archive="$IMAGE_CACHE_ROOT/xcode-archives/$digest.xip"
go build -trimpath -o "$work/bin/image-artifact" ./cmd/image-artifact
if [[ -f "$archive.state" ]]; then
  [[ ! -L "$archive" && $(stat -f '%i %z %.9Fm %.9Fc' "$archive") == "$(cat "$archive.state")" ]] || exit 1
else
  export NATIVE_XCODE_ARCHIVE_URL="${MISO_XCODE_BASE_URL:?}/$filename"
  "$work/bin/image-artifact" fetch --url-env NATIVE_XCODE_ARCHIVE_URL --output "$archive" \
    --sha256 "$digest" --size "$bytes" --timeout 14400 --ca-file /opt/homebrew/etc/openssl@3/cert.pem
  unset NATIVE_XCODE_ARCHIVE_URL
  stat -f '%i %z %.9Fm %.9Fc' "$archive" > "$archive.state.pending"
  mv "$archive.state.pending" "$archive.state"
fi
if [[ "$stock" == true ]]; then tart set candidate --random-mac; fi
tart set candidate --cpu 4 --memory 8192 --disk-size 220 --relocate-recovery
if [[ "$stock" == true ]]; then
  /bin/bash "$root/ci/grow-protected-xcode.sh" "$IMAGE_PROFILE" "$work/tart/vms/candidate" "$evidence"
fi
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
version=$(jq -er .version "$xcode")
runtime_cache="$IMAGE_CACHE_ROOT/simulator-exports"
runtime_workspace="$work/runtime-transfer"
/bin/bash "$root/ci/native-runtime-cache.sh" "$requirements" "$runtime_cache" "$runtime_workspace"
tool_workspace=
if [[ -f "$configuration/native-tools-$XCODE_VERSION.json" ]]; then
  tool_workspace=${NATIVE_TOOL_INPUTS:-$work/tool-inputs}
  tool_args=(--artifact "$work/bin/image-artifact")
  if [[ -n ${NATIVE_TOOL_INPUTS:-} ]]; then
    tool_args=(--verify)
  elif [[ -n ${NATIVE_TOOL_INPUT_REUSE:-} ]]; then
    tool_args+=(--reuse "$NATIVE_TOOL_INPUT_REUSE")
  fi
  python3 "$root/ci/prepare-native-tools.py" "$configuration/native-tools-$XCODE_VERSION.json" \
    "$tool_workspace" "${tool_args[@]}" > "$evidence/native-tools-inputs.json"
fi
args=(-var "runtime_cache_workspace=$runtime_workspace" -var vm_name=candidate -var disk_size_gb=220 -var "xcode_version=$version" -var "xcode_archive=$archive"
  -var "tool_inputs_workspace=$tool_workspace"
  -var guest_username=admin -var guest_password=admin -var "runtime_requirements=$(cat "$requirements")"
  -var "xcode_components=$(jq -c .components "$xcode")" -var "xcode_platforms=$(jq -c .platforms "$xcode")"
  -var "xcode_excluded_platforms=$(jq -c '["iOS","watchOS","tvOS","visionOS"] - .platforms' "$xcode")" -var xcode_platform_architecture=arm64)
packer validate "${args[@]}" templates/xcode.pkr.hcl > "$evidence/packer-validation.log"
"$work/bin/image-artifact" run --timeout 18000 -- packer build -color=false "${args[@]}" templates/xcode.pkr.hcl \
  > "$evidence/xcode-install.log" 2>&1
if [[ "$XCODE_FLAVOR" == slim ]]; then
  args=(-var vm_name=candidate -var "xcode_version=$version" -var guest_username=admin -var guest_password=admin
    -var "xcode_platforms=$(jq -c .platforms "$xcode")" -var "xcode_excluded_platforms=$(jq -c '["iOS","watchOS","tvOS","visionOS"] - .platforms' "$xcode")")
  if [[ "$stock" == true ]]; then
    args+=(-var preserve_installed_xcode=true -var "spotlight_build=$(jq -er .target.build "$configuration/profile.json")")
  fi
  "$work/bin/image-artifact" run --timeout 7200 -- packer build -color=false "${args[@]}" templates/slim-xcode.pkr.hcl \
    > "$evidence/slim.log" 2>&1
  if [[ "$stock" == true ]]; then
    sed -n 's/^.*tart-cli[.]slim: SPOTLIGHT_RECEIPT=//p' "$evidence/slim.log" |
      jq -se 'select(length == 1) | .[0] | select(.operation == "disable")' > "$evidence/spotlight-indexing.json"
  fi
fi
/bin/bash "$root/ci/xcode-components.sh" "$TART_HOME/vms/candidate" "$xcode" "$requirements" "$work/native-components"
cp -R "$work/native-components/evidence" "$evidence/native-components"
cp -R "$work/native-components/evidence/macos-image-components/cloud/." "$evidence/"
if [[ -f "$work/native-components/evidence/spotlight-indexing.json" ]]; then
  cp "$work/native-components/evidence/spotlight-indexing.json" "$evidence/spotlight-indexing.json"
fi
mv "$evidence/runtime-requirements.json" "$requirements"
output="$work/native-components/vm"
if [[ "$XCODE_FLAVOR" == slim && "$stock" != true ]]; then
  jq .profile.system "$xcode" > "$evidence/system-policy.json"
  privileged "$miso" bundle configure-system "$output" --output "$work/system-policy" --profile "$evidence/system-policy.json" \
    > "$evidence/system-policy-result.json"
  privileged chown -R "$(id -u):$(id -g)" "$work/system-policy"
  output="$work/system-policy/vm"
fi
mv "$output" "$work/images/xcode"
if [[ "$stock" == true ]]; then
  /bin/bash "$root/ci/shrink-isolated-image.sh" "$IMAGE_PROFILE" "$work/images/xcode" "$evidence/disk-shrink.json"
else
  privileged /bin/bash "$root/ci/shrink-image.sh" "$work/images/xcode" "$evidence/disk-shrink.json"
  privileged chown "$(id -u):$(id -g)" "$evidence/disk-shrink.json"
fi
