#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd -P)
work=${1:?Construction workspace required}
output=${2:?Evidence directory required}
variant=${3:?Variant required}
mkdir "$output"
export TART_HOME="$work/tart" TART_NO_AUTO_PRUNE=1
export SSH_ASKPASS="$root/ci/acceptance/helpers/askpass.sh" SSH_ASKPASS_REQUIRE=force DISPLAY=:0
vm_pid=
finish() {
  local status=$?
  trap - EXIT
  if [[ -n "$vm_pid" ]]; then
    tart stop candidate --timeout 30 > "$output/stop.log" 2>&1 || status=1
    wait "$vm_pid" || status=1
  fi
  exit "$status"
}
trap finish EXIT
trap 'exit 143' TERM
tart run candidate --vnc-experimental --no-graphics --no-audio --no-clipboard > "$output/vm.log" 2>&1 &
vm_pid=$!
printf '%s\n' "$vm_pid" > "$output/vm.pid"
ip=$(tart ip candidate --wait 180)
[[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
options=(-F /dev/null -o StrictHostKeyChecking=accept-new -o "UserKnownHostsFile=$output/known_hosts"
  -o ConnectTimeout=5 -o ServerAliveInterval=15 -o ServerAliveCountMax=3
  -o PubkeyAuthentication=no -o PreferredAuthentications=password -o NumberOfPasswordPrompts=1)
remote() { ssh "${options[@]}" "admin@$ip" "$@"; }
ready=false
for attempt in {1..60}; do
  if remote true </dev/null > "$output/ssh-ready.log" 2>&1; then ready=true; break; fi
  kill -0 "$vm_pid"
  sleep 1
done
[[ "$ready" == true ]] || exit 1
remote 'test "$(defaults read /Library/Preferences/com.apple.loginwindow autoLoginUser)" = admin &&
  sudo -n defaults write /Library/Preferences/com.apple.loginwindow autoLoginUserScreenLocked -bool false'
session() {
  remote 'osascript -l JavaScript -e '\''ObjC.import("CoreGraphics"); JSON.stringify(ObjC.deepUnwrap(ObjC.castRefToObject($.CGSessionCopyCurrentDictionary())))'\''' > "$output/session.json"
}
session
if jq -e '.CGSSessionScreenIsLocked == true' "$output/session.json" >/dev/null; then
  endpoint=$(sed -n 's/.*\(vnc:\/\/[^[:space:]]*\).*/\1/p' "$output/vm.log" | head -1)
  [[ -n "$endpoint" ]] || exit 1
  "$work/bin/setup-assistant" --endpoint "$endpoint" --sequence "$root/ci/construction/unlock-upgraded.json" \
    --initial-wait 10s --key-interval 150ms > "$output/unlock.log" 2>&1
fi
sleep 10
session
jq -e '.CGSSessionScreenIsLocked != true and .kCGSessionLoginDoneKey == true' "$output/session.json" >/dev/null
if [[ "$variant" == base && ${NATIVE_UPDATE_PRESERVE_TOOLS:-false} != true ]]; then
  jq --slurpfile sources "$root/config/miso/homebrew-sources.json" \
    '. + {coreRepository:$sources[0].repositories["Homebrew/homebrew-core"]}' \
    "$root/config/miso/native-update.json" > "$output/native-update.json"
  scp "${options[@]}" "$output/native-update.json" "admin@$ip:/private/tmp/native-update.json"
  remote /bin/bash -s < "$root/ci/construction/prepare-base-metadata.sh" > "$output/homebrew.log" 2>&1
  remote 'rm /private/tmp/native-update.json'
elif [[ "$variant" == base ]]; then
  classification="$root/config/miso/${IMAGE_PROFILE:?}/trust-classification.json"
  remote 'test ! -e /private/tmp/stock-trust-classification.json'
  scp "${options[@]}" "$classification" "admin@$ip:/private/tmp/stock-trust-classification.json"
  remote /usr/bin/python3 - < "$root/ci/acceptance/helpers/stock_trust.py" > "$output/trust.json"
  remote 'rm /private/tmp/stock-trust-classification.json'
fi
