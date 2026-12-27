#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
source=${1:?Source Tart image required}
configuration=${2:?Xcode configuration required}
requirements=${3:?Runtime requirements required}
work=${4:?Output directory required}
spotlight_build=${5:-}
grow=${6:-false}
[[ "$grow" == true || "$grow" == false ]] || exit 1
if [[ -n "$spotlight_build" ]]; then
  [[ "$spotlight_build" =~ ^[0-9]{2}[A-Z][0-9]+[a-z]?$ ]] || exit 1
  jq -e '.profile.preset == "slim" and .profile.system.settings.spotlightIndexing == false' "$configuration" >/dev/null
fi
[[ "$source" == /* && "$work" == /* && ! -e "$work" && ! -L "$source" ]] || exit 1
for file in disk.img nvram.bin config.json; do
  [[ -f "$source/$file" && ! -L "$source/$file" ]] || exit 1
done
mkdir -p "$work/tart/vms" "$work/evidence"
export TART_HOME="$work/tart" TART_NO_AUTO_PRUNE=1
export SSH_ASKPASS="$root/ci/acceptance/helpers/askpass.sh" SSH_ASKPASS_REQUIRE=force DISPLAY=:0
source_state() { stat -f '%N %i %z %b %m %c' "$source/"{disk.img,nvram.bin,config.json}; }
source_state > "$work/evidence/source-before.txt"
ln -s "$source" "$TART_HOME/vms/source"
tart clone source builder
tart set builder --cpu 6 --memory 12288
vm_pid=
completed=false
finish() {
  status=$?
  trap - EXIT
  if [[ -n "$vm_pid" ]]; then
    if [[ ${ready:-false} == true ]]; then
      remote 'sudo -n /sbin/shutdown -h now' </dev/null > "$work/evidence/shutdown.log" 2>&1 || true
      for attempt in {1..30}; do
        kill -0 "$vm_pid" 2>/dev/null || break
        sleep 1
      done
    fi
    tart stop builder --timeout 30 > "$work/evidence/stop.log" 2>&1 || status=1
    wait "$vm_pid" || true
  fi
  tart get builder --format json > "$work/evidence/final-state.json"
  jq -e '.State == "stopped" and .Running == false' "$work/evidence/final-state.json" >/dev/null || status=1
  source_state > "$work/evidence/source-after.txt"
  cmp "$work/evidence/source-before.txt" "$work/evidence/source-after.txt" || status=1
  if [[ "$completed" != true ]]; then status=1; fi
  if [[ "$status" == 0 && "$completed" == true ]]; then
    tart set builder --cpu "$(jq -er .cpuCount "$source/config.json")" \
      --memory "$(jq -er '.memorySize / 1048576 | floor' "$source/config.json")"
    jq '. + {vmStopped:true,sourceUnchanged:true}' "$work/evidence/native-components.json" \
      > "$work/evidence/native-components-final.json"
    mv "$work/evidence/native-components-final.json" "$work/evidence/native-components.json"
    mv "$TART_HOME/vms/builder" "$work/vm"
  fi
  exit "$status"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
guest_sip=enabled
profile_id=${IMAGE_PROFILE:-${MACOS_VERSION:-}}
if [[ -n "$profile_id" ]] && jq -e '.profile.preset == "slim"' "$configuration" >/dev/null; then
  [[ "$profile_id" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && "$profile_id" != *..* ]] || exit 1
  profile="$root/config/miso/$profile_id/profile.json"
  source "$root/ci/offline-profile.sh"
  guest_sip=$(xcode_slim_guest_sip "$profile")
  if [[ "$guest_sip" == disabled ]]; then
    spotlight_build=$(jq -er .target.build "$profile")
    (
      umask 077
      export PACKER_CONFIG="$root/config/packer.json"
      export PKR_VAR_vm_name=builder PKR_VAR_guest_username=admin PKR_VAR_guest_password="${GUEST_PASSWORD:-admin}"
      packer init "$root/templates/prepare-recovery.pkr.hcl" > "$work/packer-init.log" 2>&1
      packer build -color=false -var inspect_paired_recovery=true "$root/templates/prepare-recovery.pkr.hcl" > "$work/prepare-recovery.log" 2>&1
      if grep -Eq 'System Integrity Protection status: enabled[.]?$' "$work/prepare-recovery.log"; then
        if grep -Eq 'PAIRED_RECOVERY=incomplete$' "$work/prepare-recovery.log"; then
          export PKR_VAR_expected_version PKR_VAR_expected_build=$spotlight_build
          PKR_VAR_expected_version=$(jq -er .target.version "$profile")
          packer build -color=false "$root/templates/repair-slim-recovery.pkr.hcl" > "$work/repair-recovery.log" 2>&1
        else
          grep -Eq 'PAIRED_RECOVERY=ready$' "$work/prepare-recovery.log"
        fi
        packer build -color=false "$root/templates/disable-sip.pkr.hcl" > "$work/recovery.log" 2>&1
      else
        grep -Eq 'System Integrity Protection status: disabled[.]?$' "$work/prepare-recovery.log"
      fi
    )
  fi
fi
options=(-F /dev/null -o StrictHostKeyChecking=accept-new -o "UserKnownHostsFile=$work/evidence/known_hosts"
  -o ConnectTimeout=5 -o ServerAliveInterval=15 -o ServerAliveCountMax=3
  -o PubkeyAuthentication=no -o PreferredAuthentications=password -o NumberOfPasswordPrompts=1)
remote() { ssh "${options[@]}" "admin@$ip" "$@"; }
start_guest() {
  local boot_log=$1 attempt
  ready=false
  tart run builder --no-graphics --no-audio --no-clipboard > "$boot_log/vm.log" 2>&1 &
  vm_pid=$!
  printf '%s\n' "$vm_pid" > "$boot_log/vm.pid"
  tart ip builder --wait 180 > "$boot_log/ip.txt"
  ip=$(cat "$boot_log/ip.txt")
  [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
  for attempt in {1..120}; do
    if remote true </dev/null > "$boot_log/ssh-ready.log" 2>&1; then ready=true; break; fi
    kill -0 "$vm_pid" || exit 1
    sleep 0.5
  done
  [[ "$ready" == true ]] || exit 1
}
start_guest "$work/evidence"
if [[ "$guest_sip" == disabled ]]; then
  remote '/usr/bin/csrutil status' | grep -Ex 'System Integrity Protection status: disabled[.]?'
  remote '/usr/bin/csrutil authenticated-root status' | grep -Ex 'Authenticated Root status: enabled[.]?'
fi
if [[ "$grow" == true ]]; then
  target_gb=$(tart get builder --format json | jq -er '.Disk | numbers | select(. > 0 and . == floor)')
  for action in grow verify; do
    remote "env TARGET_DISK_SIZE_GB=$target_gb APFS_RESIZE_ACTION=$action /bin/bash -s" \
      < "$root/scripts/guest/grow-filesystem.sh" > "$work/evidence/$action-filesystem.log"
  done
fi
remote 'mkdir /private/tmp/macos-image-components'
scp "${options[@]}" "$configuration" "admin@$ip:/private/tmp/macos-image-components/xcode.json"
scp "${options[@]}" "$requirements" "admin@$ip:/private/tmp/macos-image-components/requirements.json"
scp "${options[@]}" "$root/ci/acceptance/helpers/runtime-inventory.jq" \
  "admin@$ip:/private/tmp/macos-image-components/runtime-inventory.jq"
scp "${options[@]}" "$root/ci/xcode-runtime-removals.jq" \
  "admin@$ip:/private/tmp/macos-image-components/runtime-removals.jq"
if [[ ${NATIVE_XCODE_CONSTRUCTION:-false} == true ]]; then
  scp "${options[@]}" "$root/ci/construction/record-installed-xcode.py" \
    "admin@$ip:/private/tmp/macos-image-components/record-installed-xcode.py"
  tools="$root/config/miso/$profile_id/native-tools-$(jq -er .version "$configuration").json"
  if [[ -f "$tools" ]]; then
    scp "${options[@]}" "$tools" "admin@$ip:/private/tmp/macos-image-components/tools.json"
  fi
fi
result=0
remote '/usr/bin/perl -e '\''alarm 10800; exec @ARGV'\'' /bin/bash -s' \
  < "$root/ci/guest-xcode-components.sh" > "$work/evidence/install.log" 2>&1 || result=$?
remote 'tar -cf - -C /private/tmp macos-image-components' \
  > "$work/evidence/components.tar" 2> "$work/evidence/collect.log"
tar -xf "$work/evidence/components.tar" -C "$work/evidence"
[[ "$result" == 0 ]] || { tail -n 25 "$work/evidence/install.log" >&2; exit "$result"; }
jq -e '.completed == true and .method == "xcodebuild"' \
  "$work/evidence/macos-image-components/receipt.json" > /dev/null
cp "$work/evidence/macos-image-components/receipt.json" "$work/evidence/native-components.json"
if [[ -n "$spotlight_build" ]]; then
  remote "env EXPECTED_BUILD=$spotlight_build /usr/bin/python3 -" \
    < "$root/scripts/guest/apply-launchd-policy.py" > "$work/evidence/launchd-overrides.json"
  remote "env EXPECTED_BUILD=$spotlight_build SPOTLIGHT_MODE=disable /usr/bin/python3 -" \
    < "$root/scripts/guest/spotlight-indexing.py" > "$work/evidence/spotlight.log"
  sed -n 's/^SPOTLIGHT_RECEIPT=//p' "$work/evidence/spotlight.log" | \
    jq -es --arg build "$spotlight_build" 'select(length == 1) | .[0] |
      select(.operation == "disable" and .build == $build)' > "$work/evidence/spotlight-indexing.json"
fi
remote 'rm -r /private/tmp/macos-image-components'
shutdown_guest() {
  local attempt
  remote 'sudo -n /sbin/shutdown -h now' </dev/null > "$1/shutdown.log" 2>&1 || true
  for attempt in {1..120}; do
    kill -0 "$vm_pid" 2>/dev/null || break
    sleep 1
  done
  if kill -0 "$vm_pid" 2>/dev/null; then printf 'Component installation guest did not shut down.\n' >&2; exit 1; fi
  wait "$vm_pid"
  vm_pid=
}
shutdown_guest "$work/evidence"
if [[ "$guest_sip" == disabled ]]; then
  finalization="$work/evidence/runtime-finalization"
  mkdir "$finalization"
  start_guest "$finalization"
  scp "${options[@]}" "$requirements" "admin@$ip:/private/tmp/macos-image-runtime-requirements.json"
  remote '/usr/bin/python3 - /private/tmp/macos-image-runtime-requirements.json' \
    < "$root/scripts/guest/finalize-simulator-runtimes.py" > "$finalization/receipt.json"
  remote 'rm /private/tmp/macos-image-runtime-requirements.json'
  jq --slurpfile result "$finalization/receipt.json" '.runtimeFinalization = $result[0]' \
    "$work/evidence/native-components.json" > "$finalization/components.json"
  mv "$finalization/components.json" "$work/evidence/native-components.json"
  shutdown_guest "$finalization"
fi
completed=true
