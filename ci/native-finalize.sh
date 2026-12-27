#!/bin/bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd -P)

if [[ ${1:-} == guest ]]; then
  [[ $(id -u) == 0 && "$2" == 26.7.5 ]]
  share='/Volumes/My Shared Files/control'
  jq -e '. == {version:"26.7.5",build:"25G450"}' "$share/target.json" >/dev/null
  export TART_HOME="$share/tart"
  /bin/bash "$root/scripts/remove-rosetta" candidate 26.7.5 25G450
  /usr/bin/python3 "$root/scripts/configure-screen-sharing-policy.py" "$TART_HOME/vms/candidate"
  /bin/sync
  jq -n '{target:{version:"26.7.5",build:"25G450"},rosettaRemoved:true,
    screenSharingInputPermissionConfigured:true,targetVmStarted:false,helperVmStarted:true}' \
    > "$share/finalization.json"
  exit 0
fi

version=${1:?Missing image profile}
source=${2:?Missing stopped Tart image}
receipt=${3:?Missing finalization receipt}
[[ "$version" == 26.7.5 && $(id -u) != 0 && "$source" == /* &&
   "$source" == "$(cd "$source" && pwd -P)" && "$receipt" == /* &&
   ! -e "$receipt" && ! -L "$receipt" ]]
for file in config.json disk.img nvram.bin; do
  [[ -f "$source/$file" && ! -L "$source/$file" ]]
done
require_closed() {
  local status=0 pids
  pids=$(/usr/sbin/lsof -t "$source/disk.img") || status=$?
  [[ "$status" == 1 && -z "$pids" ]] || return 1
  /usr/bin/hdiutil info -plist | plutil -convert json -o - - |
    jq -e --arg disk "$source/disk.img" 'all(.images[]?; ."image-path" != $disk)' >/dev/null
}
snapshot() { stat -f '%i %z %b %.9Fm %.9Fc' "$source/"{config.json,disk.img,nvram.bin}; }
require_closed
before=$(snapshot)
job=$(mktemp -d "$(dirname "$source")/.native-finalize.XXXXXXXX")
printf 'Native finalization workspace: %s\n' "$job"
mkdir -p "$job/share/tart/vms/candidate" "$job/read-only/ci" "$job/read-only/scripts"
cp "$root/ci/"{checkpoint-builder.sh,native-finalize.sh} "$job/read-only/ci/"
cp "$root/scripts/"{remove-rosetta,configure-screen-sharing-policy.py} "$job/read-only/scripts/"
jq .target "$root/config/miso/$version/profile.json" > "$job/share/target.json"
for file in config.json disk.img nvram.bin; do
  cp -c "$source/$file" "$job/share/tart/vms/candidate/$file"
  [[ ! "$source/$file" -ef "$job/share/tart/vms/candidate/$file" ]]
done
/bin/bash "$root/ci/checkpoint-builder.sh" "$version" "$job" \
  "$HOME/.local/share/macos-image/ci-fixtures/25G72" "$job/read-only" native-finalize
jq -e '.target == {version:"26.7.5",build:"25G450"} and .rosettaRemoved == true and
  .screenSharingInputPermissionConfigured == true and .targetVmStarted == false and
  .helperVmStarted == true' "$job/share/finalization.json" >/dev/null
[[ $(snapshot) == "$before" ]]
require_closed
for file in config.json nvram.bin; do cmp "$source/$file" "$job/share/tart/vms/candidate/$file"; done
mv -f "$job/share/tart/vms/candidate/disk.img" "$source/disk.img"
jq --arg state "$(stat -f '%i %z %.9Fm %.9Fc' "$source/disk.img")" \
  '. + {diskState:$state}' "$job/share/finalization.json" > "$receipt"
cp "$job/build.log" "${receipt%.json}-builder.log"
rm -r "$job"
