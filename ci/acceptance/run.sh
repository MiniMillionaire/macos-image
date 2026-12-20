#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd -P)
image_flavor=standard
if [[ ${XCODE_FLAVOR:-full} == slim ]]; then image_flavor=slim; fi
variant=${IMAGE_TYPE:?}
[[ "$variant" == vanilla || "$variant" == base || "$variant" == xcode ]] || exit 1
image_profile=$variant
if [[ "$variant" == xcode ]]; then image_profile=base; fi
run="${ACCEPTANCE_WORKSPACE:?}"
helpers="$root/ci/acceptance/helpers"
vm=acceptance
log="$run/runtime"
export TART_HOME="$run/tart" TART_NO_AUTO_PRUNE=1
export SSH_ASKPASS="$helpers/askpass.sh" SSH_ASKPASS_REQUIRE=force DISPLAY=:0
export PATH="$run/tools/tart.app/Contents/MacOS:$PATH"
[[ -f "$TART_HOME/vms/source/disk.img" ]] || exit 1
mkdir "$log"
policy_required=false
if [[ "$variant" == xcode ]]; then
  /bin/bash "$root/ci/acceptance/xcode-config.sh" "$run/cloud" > "$log/xcode-config.json"
  if jq -e '.configuration.profile.system // {} | any(.[]; length > 0)' "$log/xcode-config.json" >/dev/null; then
    policy_required=true
  fi
fi
expected_version=$(jq -er .target.version "$run/cloud/publication.json")
expected_build=$(jq -er .target.build "$run/cloud/publication.json")
security=legacy
expected_sip=
if [[ "$variant" != vanilla ]]; then
  source "$root/ci/offline-profile.sh"
  profile="$root/config/miso/${MACOS_VERSION:?}/profile.json"
  offline_receipt_matches_profile "$run/cloud/publication.json" "$profile" "$MACOS_VERSION"
  security=$(base_security_profile "$profile")
  if [[ "$security" != legacy ]]; then
    /usr/bin/python3 "$root/ci/acceptance/stock-construction.py" "$run/cloud" "$profile" "$variant" > "$log/stock-construction.json"
    if [[ "$variant" == xcode ]]; then
      jq -e --arg flavor "${XCODE_FLAVOR:-full}" '(.xcodeFlavor // "full") == $flavor' "$run/cloud/publication.json" >/dev/null
    fi
    expected_sip=enabled
    if jq -e '.guestSecurityProfile == "sip-disabled-no-screen-recording"' "$log/stock-construction.json" >/dev/null; then
      [[ "$variant" == xcode && "$image_flavor" == slim ]] || exit 1
      expected_sip=disabled
    fi
  fi
fi
require_control_intents=false
booted_spotlight=false
if [[ "$variant" == xcode && "$image_flavor" == slim ]]; then
  if [[ "$security" != legacy ]]; then booted_spotlight=true; fi
  require_control_intents=$(jq -r --arg version "$expected_version" '
    ($version | split(".") | map(tonumber) | .[:2] >= [27,3]) or
    .configuration.profile.system.services["com.apple.siriactionsd"] == "unchanged"
  ' "$log/xcode-config.json")
fi
source_state() {
  stat -f '%N %i %z %b %m %c' "$TART_HOME/vms/source/"{disk.img,nvram.bin,config.json}
}
source_state > "$log/source-before.txt"
tart clone source "$vm"
if [[ "$variant" == xcode ]]; then
  tart set "$vm" --cpu 6 --memory 12288
else
  tart set "$vm" --cpu 4 --memory 8192
fi
[[ $(stat -f %i "$TART_HOME/vms/source/disk.img") != "$(stat -f %i "$TART_HOME/vms/$vm/disk.img")" ]] || exit 1
if [[ "$security" != legacy ]]; then
  /usr/bin/python3 "$root/ci/acceptance/stock-privacy.py" "$TART_HOME/vms/$vm/disk.img" > "$log/stock-privacy.json"
fi
vm_pid=
watchdog_pid=
finish() {
  local status=$?
  trap - EXIT
  if [[ -n "$vm_pid" ]]; then
    if [[ "$variant" == xcode ]] && declare -F remote >/dev/null; then
      remote "/usr/bin/perl -e 'alarm 90; exec @ARGV' /bin/bash -s" < "$helpers/diagnostics.sh" > "$log/diagnostics.tar" 2> "$log/diagnostics.log" || status=1
    fi
    tart stop "$vm" --timeout 30 > "$log/stop.log" 2>&1 || status=1
    wait "$vm_pid" || true
  fi
  if [[ -n "$watchdog_pid" ]]; then
    kill "$watchdog_pid" 2>/dev/null || true
    wait "$watchdog_pid" 2>/dev/null || true
  fi
  tart get "$vm" --format json > "$log/final-state.json"
  jq -e '.State == "stopped" and .Running == false' "$log/final-state.json" >/dev/null || status=1
  source_state > "$log/source-after.txt"
  unchanged=true
  cmp "$log/source-before.txt" "$log/source-after.txt" || { unchanged=false; status=1; }
  jq --argjson code "$status" --argjson unchanged "$unchanged" \
    '{exitCode:$code,vmStarted:true,vmStopped:(.State == "stopped" and .Running == false),sourceUnchanged:$unchanged,sourceCheck:"APFS clone isolation and source inode, size, allocation, modification and change times"}' \
    "$log/final-state.json" > "$log/runtime-status.json"
  exit "$status"
}
trap finish EXIT
trap 'exit 124' TERM
controller_pid=$$
limit=1500
if [[ "$variant" == xcode ]]; then limit=3600; fi
(sleep "$limit"; kill -TERM "$controller_pid") &
watchdog_pid=$!
key_policy=(-o StrictHostKeyChecking=accept-new)
pin_first_boot=false
if [[ "$security" != legacy ]]; then
  key_reader="$root/ci/construction/bottle-layer/guest-public-key.py"
  if [[ $(jq -r .vmStarted "$run/cloud/publication.json") == true ]]; then
    /usr/bin/python3 "$key_reader" "$TART_HOME/vms/$vm/disk.img" > "$log/known_hosts"
  else
    pin_first_boot=true
  fi
  key_policy=(-o StrictHostKeyChecking=yes -o HostKeyAlias=miso-bootstrap-fixture -o GlobalKnownHostsFile=/dev/null)
fi
options=(-F /dev/null "${key_policy[@]}" -o "UserKnownHostsFile=$log/known_hosts" -o ConnectTimeout=5 -o ServerAliveInterval=10 -o ServerAliveCountMax=3 -o NumberOfPasswordPrompts=1 -o PubkeyAuthentication=no -o PreferredAuthentications=password)
remote() { ssh "${options[@]}" "admin@$ip" "$@"; }
vnc() {
  /usr/bin/env \
    "SSH_ASKPASS=$SSH_ASKPASS" SSH_ASKPASS_REQUIRE=force DISPLAY=:0 \
    "VNC_AUTH=${VNC_AUTH:-}" "VNC_AUTH_ONLY=$security" \
    /bin/sh -c 'umask 022; exec "$@"' vnc-client \
    /bin/bash "$helpers/vnc-probe.sh" "$run/tools/vnc-smoke" "$@"
}
remote_script() {
  local name=$1 file=$2
  shift 2
  printf '\n::group::%s\n' "$name"
  scp "${options[@]}" "$file" "admin@$ip:/private/tmp/miso-acceptance-step.sh" >> "$log/scp.log" 2>&1
  local status=0 timeout=900 interpreter=/bin/bash
  if [[ "$file" == *.py ]]; then interpreter=/usr/bin/python3; fi
  if [[ "$name" == runtime-startup ]]; then timeout=1800; fi
  remote "env EXPECTED_VERSION=$expected_version EXPECTED_BUILD=$expected_build BASE_SECURITY_PROFILE=$security EXPECTED_GUEST_SIP=$expected_sip $* /usr/bin/perl -e 'alarm $timeout; exec @ARGV' $interpreter /private/tmp/miso-acceptance-step.sh" </dev/null 2>&1 | tee "$log/$name.log" || status=$?
  printf '::endgroup::\n'
  printf '%s %s\n' "$name" "$status" >> "$log/checks.tsv"
  return "$status"
}
session_state() {
  remote 'osascript -l JavaScript -e '\''ObjC.import("CoreGraphics"); JSON.stringify(ObjC.deepUnwrap(ObjC.castRefToObject($.CGSessionCopyCurrentDictionary())))'\''' > "$log/session-$1.json"
}
system_policy() {
  local label=$1
  if remote 'test -f "/Library/Application Support/MISO/system-policy.json"' </dev/null; then
    printf '\n::group::Verify system policy (%s)\n' "$label"
    remote 'cat "/Library/Application Support/MISO/system-policy.json"' > "$log/system-policy-$label-receipt.json"
    if [[ "$policy_required" == true ]]; then
      jq -e --slurpfile expected "$log/xcode-config.json" --argjson bootedSpotlight "$booted_spotlight" '
        $expected[0].configuration.profile.system as $policy |
        if $bootedSpotlight then
          $policy.settings.spotlightIndexing == false and .policy == ($policy | del(.settings.spotlightIndexing))
        else .policy == $policy end' "$log/system-policy-$label-receipt.json" >/dev/null
    fi
    local binary=${MISO_SYSTEM_POLICY_BINARY:-$(command -v miso)}
    scp "${options[@]}" "$binary" "admin@$ip:/private/tmp/miso-policy-verifier" >> "$log/scp.log" 2>&1
    local status=0
    remote "sudo -n /private/tmp/miso-policy-verifier bundle verify-system-policy --output /private/tmp/miso-policy-$label" \
      > "$log/system-policy-$label.json" 2> "$log/system-policy-$label.log" || status=$?
    remote "sudo -n tar -czf - -C /private/tmp miso-policy-$label" \
      > "$log/system-policy-$label.tar.gz" 2>> "$log/system-policy-$label.log" || status=1
    cat "$log/system-policy-$label.json"
    if [[ "$status" != 0 ]]; then tail -n 12 "$log/system-policy-$label.log" >&2; fi
    printf '::endgroup::\n'
    printf 'system-policy-%s %s\n' "$label" "$status" >> "$log/checks.tsv"
    return "$status"
  else
    local status=$?
    [[ "$status" == 1 ]] || return "$status"
    if [[ "$policy_required" == true ]]; then
      printf 'Required system policy receipt is missing from the guest.\n' >&2
      return 1
    fi
  fi
}
boot_cycles=${MISO_BOOT_CYCLES:-1}
if [[ "$security" != legacy ]]; then boot_cycles=2; fi
[[ "$boot_cycles" == 1 || "$boot_cycles" == 2 ]] || exit 1
monotonic() { /usr/bin/perl -MTime::HiRes=clock_gettime,CLOCK_MONOTONIC -e 'printf "%.6f\n", clock_gettime(CLOCK_MONOTONIC)'; }
for ((boot=1; boot<=boot_cycles; boot++)); do
  started=$(monotonic)
  tart run "$vm" --no-graphics --no-audio --no-clipboard > "$log/vm-$boot.log" 2>&1 &
  vm_pid=$!
  printf '%s\n' "$vm_pid" > "$log/vm.pid"
  tart ip "$vm" --wait 300 > "$log/ip.txt"
  ip=$(cat "$log/ip.txt")
  [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
  if [[ "$pin_first_boot" == true && "$boot" == 1 ]]; then
    for attempt in {1..36}; do
      kill -0 "$vm_pid" || exit 1
      # Activate socket-launched sshd before reading its newly generated identity from disk.
      if ! /usr/bin/ssh-keyscan -T 3 -t ed25519 "$ip" >/dev/null 2>&1; then
        sleep 1
        continue
      fi
      probe=$(mktemp -d "$log/.host-key.XXXXXXXX")
      cp -c "$TART_HOME/vms/$vm/disk.img" "$probe/disk.img"
      status=0
      /usr/bin/python3 "$key_reader" "$probe/disk.img" > "$log/known_hosts" || status=$?
      rm "$probe/disk.img" && rmdir "$probe"
      [[ "$status" != 0 ]] || break
      [[ "$status" == 75 ]] || exit "$status"
      sleep 2
    done
    [[ -s "$log/known_hosts" ]] || exit 1
  fi
  ready=false
  for attempt in {1..120}; do
    if remote true </dev/null > "$log/ssh-ready-$boot.log" 2>&1; then ready=true; break; fi
    kill -0 "$vm_pid" || exit 1
    sleep 0.25
  done
  [[ "$ready" == true ]] || exit 1
  elapsed=$(awk -v start="$started" -v end="$(monotonic)" 'BEGIN {printf "%.3f", end-start}')
  printf '%s\t%s\n' "$boot" "$elapsed" >> "$log/boot-times.tsv"
  printf '::notice::Boot %s: SSH ready after %s seconds.\n' "$boot" "$elapsed"
  remote_script "health-boot-$boot" "$helpers/health.sh"
  boot_events=$(sed -n 's/^BOOT_EVENTS=//p' "$log/health-boot-$boot.log")
  boot_session=$(sed -n 's/^BOOT_SESSION=//p' "$log/health-boot-$boot.log")
  [[ "$boot_events" =~ ^[0-9]+$ && "$boot_events" -gt 0 && "$boot_session" =~ ^[0-9A-Fa-f-]{36}$ ]] || exit 1
  if ((boot == 1)); then
    initial_boot_events=$boot_events
    if [[ $(jq -r .vmStarted "$run/cloud/publication.json") == false ]]; then
      [[ "$initial_boot_events" == 1 ]] || exit 1
    fi
    if [[ "$security" != legacy ]]; then
      config="$root/config/miso/$expected_version"
      brew_version=$(jq -er '.homebrewVersion | select(test("^[0-9]+([.][0-9]+){2}$"))' "$config/base.json")
      brew_commit=$(jq -er --arg build "$expected_build" 'select(.target.build == $build) |
        .homebrewCommit | select(test("^[a-f0-9]{40}$"))' "$config/profile.json")
      remote_script bootstrap-runtime "$helpers/bootstrap-runtime.sh" "EXPECTED_BREW=$brew_version" "EXPECTED_BREW_COMMIT=$brew_commit"
    fi
  fi
  [[ "$boot_events" -eq $((initial_boot_events + boot - 1)) ]] || exit 1
  if [[ "$variant" == xcode && "$boot" == 1 ]]; then
    scp "${options[@]}" "$log/xcode-config.json" "admin@$ip:/private/tmp/offline-xcode-config.json" >> "$log/scp.log" 2>&1
    scp "${options[@]}" "$helpers/runtime-inventory.jq" "admin@$ip:/private/tmp/runtime-inventory.jq" >> "$log/scp.log" 2>&1
    startup_status=0
    remote_script runtime-startup "$helpers/xcode-runtime-startup.sh" || startup_status=$?
    remote 'tar -cf - -C /private/tmp --exclude=macos-image-runtime-startup/DerivedData macos-image-runtime-startup' > "$log/runtime-startup.tar" || startup_status=1
    [[ "$startup_status" == 0 ]] || exit "$startup_status"
  fi
  ready=false
  for attempt in {1..40}; do
    if remote 'test "$(stat -f %Su /dev/console)" = admin' </dev/null > "$log/ready.log" 2>&1; then ready=true; break; fi
    sleep 5
  done
  [[ "$ready" == true ]] || exit 1
  if [[ "$security" != legacy ]]; then
    scp "${options[@]}" "${profile%/*}/trust-classification.json" \
      "admin@$ip:/private/tmp/stock-trust-classification.json" >> "$log/scp.log" 2>&1
    remote_script "stock-trust-$boot" "$helpers/stock_trust.py"
    remote_script "stock-protections-$boot" "$helpers/stock-protections.sh"
    jq -e --arg session "$boot_session" '.bootSession == $session' "$log/stock-protections-$boot.log" >/dev/null
    if [[ "$booted_spotlight" == true ]]; then
      remote_script "spotlight-$boot" "$root/scripts/guest/spotlight-indexing.py" SPOTLIGHT_MODE=verify
    fi
  fi
  system_policy "boot-$boot"
  if [[ $expected_sip == disabled ]]; then
    jq -en --arg boot "$boot_session" --slurpfile observed "$log/system-policy-boot-$boot.json" \
      --slurpfile plan "$log/system-policy-boot-$boot-receipt.json" '
      [$plan[0].services[] | select(.status == "configured")] as $services |
      select($observed[0].runtimeVerified == true and all($services[]; .state == "disabled")) |
      [$services[] | .label as $label | .domains[] | [., $label]] | unique as $targets |
      {bootSession:$boot,configuredServices:$observed[0].configuredServices,disabledTargets:($targets | length)} |
      select(.configuredServices == ([$services[].label] | unique | length))' > "$log/service-coverage-$boot.json"
  fi
  if [[ "$require_control_intents" == true ]]; then
    status=0
    remote "/usr/bin/perl -e 'alarm 30; exec @ARGV' /usr/bin/shortcuts list >/dev/null" \
      </dev/null > "$log/control-intents-boot-$boot.log" 2>&1 || status=$?
    printf 'control-intents-boot-%s %s\n' "$boot" "$status" >> "$log/checks.tsv"
    [[ "$status" == 0 ]] || exit "$status"
  fi
  if ((boot < boot_cycles)); then
    shutdown_status=0
    remote 'sudo -n /sbin/shutdown -h now' </dev/null > "$log/shutdown-$boot.log" 2>&1 || shutdown_status=$?
    [[ "$shutdown_status" == 0 || "$shutdown_status" == 255 ]] || exit "$shutdown_status"
    for attempt in {1..120}; do
      kill -0 "$vm_pid" 2>/dev/null || break
      sleep 1
    done
    if kill -0 "$vm_pid" 2>/dev/null; then printf 'Guest did not shut down normally.\n' >&2; exit 1; fi
    wait "$vm_pid"
    vm_pid=
    tart get "$vm" --format json > "$log/shutdown-state-$boot.json"
    jq -e '.State == "stopped" and .Running == false' "$log/shutdown-state-$boot.json" >/dev/null
    sleep 10
  fi
done
jq -Rn '[inputs | split("\t") | {boot:(.[0]|tonumber),sshSeconds:(.[1]|tonumber)}]' \
  < "$log/boot-times.tsv" > "$log/boot-times.json"
printf "::notice::VM started; waiting for the guest desktop.\n"
remote_script original-requirements "$root/scripts/guest/verify-image.sh" "IMAGE_PROFILE=$image_profile" "IMAGE_FLAVOR=$image_flavor" GUEST_USERNAME=admin ALLOW_NOTIFICATION_CENTER=true
if [[ "$variant" == xcode ]]; then
  scp "${options[@]}" "$log/xcode-config.json" "admin@$ip:/private/tmp/offline-xcode-config.json" >> "$log/scp.log" 2>&1
  remote_script xcode-tools "$helpers/xcode-tools.sh"
  remote_script xcode-ddi "$helpers/xcode-ddi.sh"
  if [[ "$security" == legacy ]]; then remote_script xcode-gui "$helpers/xcode-gui.sh"; fi
  remote_script compile "$helpers/xcode-compile.sh"
  remote_script mobile-tools "$helpers/xcode-mobile-tools.sh"
  while IFS=$'\t' read -r platform build; do
    remote_script "simulator-$platform-$build" "$helpers/xcode-simulator.sh" \
      "MISO_SIMULATOR_PLATFORM=$platform" "MISO_SIMULATOR_BUILD=$build"
  done < <(jq -r '.runtimes[] | [(.platform | ascii_downcase), .build] | @tsv' "$log/xcode-config.json")
  if [[ "$security" == legacy ]]; then remote 'osascript -e '\''tell application id "com.apple.dt.Devices" to quit'\'''; fi
else
  remote_script compile "$helpers/guest.sh"
fi
if SSH_ASKPASS="$helpers/wrong-askpass.sh" remote true </dev/null > "$log/ssh-negative.log" 2>&1; then exit 1; fi
grep -q 'Permission denied' "$log/ssh-negative.log"
session_state before-vnc
vnc "$ip" admin > "$log/vnc-positive.json"
session_state after-vnc
negative=0
vnc "$ip" wrong-password > "$log/vnc-negative.json" || negative=$?
[[ "$negative" == 2 ]] || exit 1
session_state after-negative
remote 'if pkgutil --pkg-info com.apple.pkg.RosettaUpdateAuto; then exit 1; fi; test ! -e /Library/Apple/usr/libexec/oah/libRosettaRuntime' > "$log/no-rosetta.log" 2>&1
if [[ "$variant" != vanilla ]]; then
  remote_script base-tools "$helpers/base-extra.sh"
  if [[ "$security" == legacy ]]; then
    remote_script accessibility-layout "$helpers/accessibility-layout.sh"
    remote_script safari "$helpers/safari.sh"
    remote 'osascript -e '\''tell application "Safari" to quit'\'''
  else
    remote_script time-machine "$helpers/time-machine-state.py"
    remote_script safari-service "$helpers/safari.sh" SAFARI_STATUS_ONLY=true
  fi
fi
VNC_AUTH=ard vnc "$ip" admin > "$log/ard-positive.json"
negative=0
VNC_AUTH=ard vnc "$ip" wrong-password > "$log/ard-negative.json" || negative=$?
[[ "$negative" == 2 ]] || exit 1
printf 'remote-authentication 0\n' >> "$log/checks.tsv"
remote 'stat -f %Su /dev/console; ps -axo pid,ppid,etime,comm | egrep "(Finder|Dock|screensharing|loginwindow)"' > "$log/desktop-processes.txt"
remote_script health "$helpers/health.sh"
expected_boot_events=$((initial_boot_events + boot_cycles - 1))
grep -qx "BOOT_EVENTS=$expected_boot_events" "$log/health.log"
grep -qx "BOOT_SESSION=$boot_session" "$log/health.log"
jq -n --argjson inherited "$((initial_boot_events - 1))" --argjson boots "$boot_cycles" \
  --argjson total "$expected_boot_events" \
  '{inherited:$inherited,acceptance:$boots,total:$total}' > "$log/boot-events.json"
if [[ "$variant" == xcode && "$security" == legacy ]]; then remote_script dismiss-notifications "$helpers/dismiss-notifications.sh"; fi
remote_script final-desktop "$root/scripts/guest/verify-image.sh" "IMAGE_PROFILE=$image_profile" "IMAGE_FLAVOR=$image_flavor" GUEST_USERNAME=admin ALLOW_NOTIFICATION_CENTER=true
system_policy final
source "$helpers/credentials.sh"
verify_credential_persistence
printf 'RUNTIME_ACCEPTANCE_PASSED\n'
