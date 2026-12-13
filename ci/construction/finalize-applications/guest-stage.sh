#!/bin/bash
set -euo pipefail
umask 077
stage=/Volumes/My\ Shared\ Files/bottle-inputs
out=/Volumes/My\ Shared\ Files/bottle-evidence
scratch=$(mktemp -d /private/tmp/miso-base-final.XXXXXXXX)
finish() {
  local rc=$?
  trap - EXIT
  if [[ $rc == 0 ]]; then
    cd /private/tmp
    [[ "$scratch" == /private/tmp/miso-base-final.* && ! -L "$scratch" ]] && sudo -n /bin/rm -rf -- "$scratch" || rc=1
  fi
  printf '%s\n' "$rc" > "$out/exit"
  sudo -n /sbin/shutdown -h now
  exit "$rc"
}
trap finish EXIT
[[ $1 == finalize && $(id -un) == admin && $(sysctl -n kern.hv_vmm_present) == 1 ]]
[[ $(sysctl -n hw.model) =~ ^VirtualMac[0-9]+,[0-9]+$ ]]
cd "$scratch"
/bin/cp -R "$stage/inputs" "$scratch/inputs"
/bin/cp "$stage/miso" "$scratch/miso"
/bin/chmod 700 "$scratch/miso"
[[ $(/usr/bin/shasum -a 256 "$scratch/miso" | awk '{print $1}') == "$(cat "$stage/miso.sha256")" ]]
/usr/bin/codesign --verify --strict "$scratch/miso"
/usr/bin/python3 -B "$stage/guest.py" "$scratch" "$out" "$stage"
