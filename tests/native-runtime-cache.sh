#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
fixture=$(cd "$(mktemp -d)" && pwd -P)
trap 'rm -rf "$fixture"' EXIT
req="$fixture/requirements.json"
jq -n '{runtimes:[{platform:"iOS",build:"24B8117"},{platform:"iOS",build:"24B91016s"}]}' > "$req"
cache() { /bin/bash "$root/ci/native-runtime-cache.sh" "$1" "$req" "$fixture/cache" "$fixture/$2"; }
cache prepare full
[[ -z $(ls -A "$fixture/full/inputs") ]]
printf 'standard\n' > "$fixture/full/exports/iOS-24B8117.dmg"
printf 'duo\n' > "$fixture/full/exports/iOS-24B91016s.dmg"
cache store full
cache prepare slim
for file in iOS-24B8117.dmg iOS-24B91016s.dmg; do
  cmp "$fixture/full/exports/$file" "$fixture/slim/inputs/$file"
  [[ ! "$fixture/full/exports/$file" -ef "$fixture/slim/inputs/$file" ]]
done
printf 'changed\n' > "$fixture/full/exports/iOS-24B8117.dmg"
cache store full
cmp "$fixture/cache/iOS-24B8117.dmg" "$fixture/slim/inputs/iOS-24B8117.dmg"
rm "$fixture/cache/iOS-24B91016s.dmg"
ln -s "$fixture/full/exports/iOS-24B8117.dmg" "$fixture/cache/iOS-24B91016s.dmg"
if cache prepare redirected; then exit 1; fi
rm "$fixture/cache/iOS-24B91016s.dmg" "$fixture/full/exports/iOS-24B91016s.dmg"
ln -s "$fixture/full/exports/iOS-24B8117.dmg" "$fixture/full/exports/iOS-24B91016s.dmg"
if cache store full; then exit 1; fi
printf 'PASSED: simulator exports are isolated by build, cloned on reuse and checked for redirection.\n'
