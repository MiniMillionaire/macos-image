#!/bin/bash
set -euo pipefail
umask 077
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_INSTALL_FROM_API=1 PYTHONDONTWRITEBYTECODE=1
export PATH=/opt/homebrew/bin:/opt/homebrew/sbin:/usr/bin:/bin:/usr/sbin:/sbin
input='/Volumes/My Shared Files/bottle-inputs'
out='/Volumes/My Shared Files/bottle-evidence'
local_stage=$(mktemp -d /private/tmp/miso-bottle-stage.XXXXXXXX)
trap 'rm -rf -- "$local_stage"' EXIT
cp "$input/miso" "$local_stage/miso"
chmod 0700 "$local_stage/miso"
[[ $(shasum -a 256 "$local_stage/miso" | awk '{print $1}') == "$(cat "$input/miso.sha256")" ]]
codesign --verify --strict "$local_stage/miso"
[[ $(/usr/bin/id -u) != 0 && $(/usr/bin/id -un) == admin ]]
[[ $(/usr/bin/sw_vers -productVersion) == "$(cat "$input/version")" && $(/usr/bin/sw_vers -buildVersion) == "$(cat "$input/build")" ]]
pin=$(cat "$input/selection.sha256")
[[ $(shasum -a 256 "$input/selection.json" | awk '{print $1}') == "$pin" ]]
case "$1" in
  factory)
    roots=()
    while IFS= read -r formula; do roots+=(--formula "$formula"); done < "$input/roots"
    "$local_stage/miso" base bottles install-guest --resolution "$input/resolution" --bottles "$input/bottles" \
      --selection-sha256 "$pin" "${roots[@]}" --output "$local_stage/install" </dev/null > "$out/install-guest.json"
    cp "$local_stage/install/journal.json" "$out/install-journal.json"
    ;;
  cold) ;;
  *) exit 64 ;;
esac
"$local_stage/miso" base bottles verify-runtime --selection "$input/selection.json" --selection-sha256 "$pin" \
  --output "$local_stage/runtime" </dev/null > "$out/verify-runtime.json"
cp "$local_stage/runtime/journal.json" "$out/runtime-journal.json"
/usr/bin/python3 -B "$input/postinstall.py" "$input/selection.json" </dev/null > "$out/postinstall.json"
/usr/sbin/diskutil info -plist /System/Volumes/Data > "$out/data.plist"
/usr/sbin/sysctl -n kern.bootsessionuuid > "$out/boot-session"
