#!/bin/bash
set -euo pipefail
umask 022
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
input='/Volumes/My Shared Files/bottle-inputs'
out='/Volumes/My Shared Files/bottle-evidence'
local_stage=$(mktemp -d /private/tmp/miso-application-stage.XXXXXXXX)
service=''
offline=false
finish() {
  rc=$?
  trap - EXIT
  if [[ $offline == true ]]; then
    sudo -n /sbin/ifconfig en0 up || rc=1
    sudo -n networksetup -setnetworkserviceenabled "$service" on || rc=1
    [[ $(networksetup -getnetworkserviceenabled "$service") == Enabled ]] || rc=1
  fi
  if [[ $rc == 0 ]]; then
    cd /private/tmp
    [[ "$local_stage" == /private/tmp/miso-application-stage.* && ! -L "$local_stage" ]] && /bin/rm -rf -- "$local_stage" || rc=1
  fi
  printf '%s\n' "$rc" > "$out/exit"
  sudo -n /sbin/shutdown -h now
  exit "$rc"
}
trap finish EXIT
[[ $(id -u) != 0 && $(id -un) == admin ]]
[[ $(sysctl -n kern.hv_vmm_present) == 1 && $(sysctl -n hw.model) =~ ^VirtualMac[0-9]+,[0-9]+$ ]]
cd "$local_stage"
cp "$input/miso" miso
chmod 700 miso
[[ $(shasum -a 256 miso | awk '{print $1}') == "$(cat "$input/miso.sha256")" ]]
codesign --verify --strict miso
cp "$input/recipe.json" recipe.json
recipe=$(cat "$input/recipe.sha256")
[[ $(shasum -a 256 recipe.json | awk '{print $1}') == "$recipe" ]]
python=/usr/bin/python3
"$python" -B "$input/transfer.py" "$input" "$local_stage"
sysctl -n kern.bootsessionuuid > "$out/boot-session"
if [[ $1 == runtime ]]; then
  "$python" -B "$input/check-runtime.py" recipe.json "$local_stage" > "$out/runtime.json"
  exit
fi
[[ $1 == applications ]]
./miso base bottles verify-runtime --selection "$input/selection.json" \
  --selection-sha256 "$(cat "$input/selection.sha256")" --output "$local_stage/cold-03" > "$out/source-runtime.json"
service=$(networksetup -listallnetworkservices | sed '1d')
[[ -n "$service" && "$service" != *$'\n'* && "$service" != \** ]]
[[ $(networksetup -getnetworkserviceenabled "$service") == Enabled ]]
offline=true
sudo -n networksetup -setnetworkserviceenabled "$service" off
sudo -n /sbin/ifconfig en0 down
[[ $(networksetup -getnetworkserviceenabled "$service") == Disabled ]]
for stage in ruby packages taps gcm; do
  printf 'Installing pinned %s inputs\n' "$stage"
  "$python" -B "$input/guest-software/run.py" --workspace "$local_stage" --stage "$stage" \
    --recipe recipe.json --recipe-sha256 "$recipe" --miso "$local_stage/miso" --miso-sha256 "$(cat "$input/miso.sha256")" \
    --output "$local_stage/$stage-result"
  cp "$local_stage/$stage-result/result.json" "$out/$stage.json"
done
