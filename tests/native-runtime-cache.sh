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
std=iOS-24B8117
duo=iOS-24B91016s
package="iOS Duo.exportedBundle"
mkdir -p "$fixture/full/exports/$std" "$fixture/full/exports/$duo/$package"
printf 'standard\n' > "$fixture/full/exports/$std/iOS.dmg"
printf 'signed metadata\n' > "$fixture/full/exports/$duo/$package/catalog.jwt"
printf 'duo\n' > "$fixture/full/exports/$duo/$package/asset.aar"
cache store full
cache prepare slim
for file in "$std/iOS.dmg" "$duo/$package/catalog.jwt" "$duo/$package/asset.aar"; do
  cmp "$fixture/full/exports/$file" "$fixture/slim/inputs/$file"
  [[ ! "$fixture/full/exports/$file" -ef "$fixture/slim/inputs/$file" ]]
done
printf 'changed\n' > "$fixture/full/exports/$std/iOS.dmg"
cache store full
cmp "$fixture/cache/$std/iOS.dmg" "$fixture/slim/inputs/$std/iOS.dmg"
mv "$fixture/cache/$duo" "$fixture/original"
ln -s "$fixture/original" "$fixture/cache/$duo"
if cache prepare redirected; then exit 1; fi
rm "$fixture/cache/$duo"
ln -s "$fixture/full/exports/$std/iOS.dmg" "$fixture/full/exports/$duo/$package/escape"
if cache store full; then exit 1; fi
printf 'PASSED: DMGs and signed export bundles retain their names, metadata and build isolation.\n'
