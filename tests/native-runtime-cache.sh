#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
fixture=$(cd "$(mktemp -d)" && pwd -P)
trap 'rm -rf "$fixture"' EXIT
mkdir "$fixture/bin"
export FIXTURE="$fixture" PATH="$fixture/bin:$PATH"
req="$fixture/requirements.json"
jq -n '{runtimes:[{platform:"iOS",build:"24B8117",version:"27.2"},{platform:"iOS",build:"24B91016s",version:"27.2"}]}' > "$req"
cat > "$fixture/bin/xcodebuild" <<'MOCK'
#!/bin/bash
set -eu
[[ "$1" == -downloadPlatform && "$2" == iOS && "$3" == -buildVersion && "$5" == -architectureVariant && "$6" == arm64 && "$7" == -exportPath ]]
echo "$4" >> "$FIXTURE/downloads"
case "$4" in
  24B8117) printf 'standard\n' > "$8/iOS.dmg" ;;
  24B91016s)
    bundle="$8/iOS Duo.exportedBundle"
    mkdir -p "$bundle/Restore"
    printf 'duo\n' > "$bundle/Restore/payload"
    jq -n --arg build "$4" '{MobileAssetProperties:{Build:$build,SimulatorVersion:"27.2"}}' | plutil -convert binary1 -o "$bundle/ExportedMetadata.plist" -
    ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$fixture/bin/xcodebuild"
prepare() { /bin/bash "$root/ci/native-runtime-cache.sh" "$req" "$fixture/cache" "$fixture/$1"; }
prepare full
prepare slim
std=iOS-24B8117
duo=iOS-24B91016s
for file in "$std/iOS.dmg" "$duo/iOS Duo.exportedBundle/ExportedMetadata.plist" "$duo/iOS Duo.exportedBundle/Restore/payload"; do
  cmp "$fixture/full/$file" "$fixture/slim/$file"
  [[ ! "$fixture/cache/$file" -ef "$fixture/slim/$file" ]]
done
[[ $(wc -l < "$fixture/downloads") -eq 2 ]]
ln -s "$fixture/full/$std/iOS.dmg" "$fixture/cache/$duo/iOS Duo.exportedBundle/escape"
if prepare redirected; then exit 1; fi
rm "$fixture/cache/$duo/iOS Duo.exportedBundle/escape"
plutil -replace MobileAssetProperties.Build -string 24B8117 "$fixture/cache/$duo/iOS Duo.exportedBundle/ExportedMetadata.plist"
if prepare wrong-build; then exit 1; fi
jq -n '{runtimes:[{platform:"iOS",build:"24C123",version:"27.3"}]}' > "$req"
prepare unavailable
[[ ! -e "$fixture/unavailable/iOS-24C123" && ! -e "$fixture/cache/iOS-24C123" ]]
printf 'PASSED: DMGs and signed bundles are fetched once, kept separate by build and shared read-only.\n'
