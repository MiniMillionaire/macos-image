#!/bin/bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd -P)
source "$root/ci/checkpoint-carrier.sh"
version=$1 flavor=$2 parent=$3 candidate=$4 xcode=$5 evidence=$6
case "$version" in 26.6|26.6.1|26.7.5) ;; *) exit 1 ;; esac
case "$flavor" in full|slim) ;; *) exit 1 ;; esac
[[ $(id -u) != 0 && "$candidate" == /* && ! -e "$candidate" && ! -L "$candidate" ]]
for file in config.json disk.img nvram.bin; do [[ -f "$parent/$file" && ! -L "$parent/$file" ]]; done
mkdir "$candidate"
if [[ "$flavor" == full ]]; then
  [[ $(stat -f %d "$parent") == "$(stat -f %d "$candidate")" ]]
  for file in config.json disk.img nvram.bin; do
    cp -c "$parent/$file" "$candidate/$file"
    [[ ! "$parent/$file" -ef "$candidate/$file" ]]
  done
  exit 0
fi
job=$(mktemp -d "$(dirname "$candidate")/.slim-policy.XXXXXXXX")
mount="$job/mount" attached=false
trap carrier_cleanup EXIT
mkdir -p "$job/share" "$job/readonly/ci" "$mount"
cp "$root/ci/"{checkpoint-builder.sh,guest-xcode-slim.sh} "$job/readonly/ci/"
cp "$(command -v miso)" "$job/readonly/miso"
jq -e '.profile.system | select((.settings | has("gatekeeperEnabled") | not) and
  .settings.securityDataUpdates == true and .settings.spotlightIndexing == false)' "$xcode" > "$evidence/system-policy.json"
jq 'del(.settings.spotlightIndexing)' "$evidence/system-policy.json" > "$job/readonly/system-policy.json"
capacity=$(( $(stat -f %z "$parent/disk.img") + 17179869184 ))
archive="$job/share/workspace.sparseimage"
hdiutil create -size "${capacity}b" -fs APFS -type SPARSE -volname MISOSlimPolicy "$archive" > "$job/create.log"
carrier_mount "$archive" readwrite
expected_uuid=$volume_uuid
mkdir -p "$mount/work/source"
/usr/bin/rsync -S "$parent/"{config.json,disk.img,nvram.bin} "$mount/work/source/"
carrier_detach
/bin/bash "$root/ci/checkpoint-builder.sh" "$version" "$job" "$HOME/.local/share/macos-image/ci-fixtures/25G72" "$job/readonly" xcode-slim
carrier_mount "$archive" readonly
[[ "$volume_uuid" == "$expected_uuid" ]]
jq -e --slurpfile policy "$job/readonly/system-policy.json" '
  .sourceUnchanged == true and .vmStarted == false and .policy.policy == $policy[0]
' "$job/share/system-policy-result.json" >/dev/null
for file in config.json disk.img nvram.bin; do [[ -f "$mount/work/result/vm/$file" && ! -L "$mount/work/result/vm/$file" ]]; done
for file in config.json nvram.bin; do
  cmp "$parent/$file" "$mount/work/result/vm/$file"
  cp -c "$parent/$file" "$candidate/$file"
done
cp -c "$parent/disk.img" "$candidate/disk.img"
[[ ! "$candidate/disk.img" -ef "$parent/disk.img" ]]
python3 "$root/ci/copy-policy-image.py" "$mount/work/result/vm/disk.img" "$candidate/disk.img" > "$evidence/system-policy-copy.json"
cp "$job/share/system-policy-result.json" "$evidence/system-policy-result.json"
carrier_detach
trap - EXIT
rm -r "$job"
