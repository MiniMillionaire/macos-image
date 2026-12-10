#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
fixture=$(cd "$(mktemp -d)" && pwd -P)
trap 'rm -rf "$fixture"' EXIT
mkdir -p "$fixture/bin" "$fixture/cache" "$fixture/work" "$fixture/evidence"
cat > "$fixture/bin/miso" <<'SCRIPT'
#!/bin/bash
set -euo pipefail
[[ "$1 $2" == 'bundle pull' && "$4" == --output ]] || exit 1
mkdir -p "$5/vm"
for file in disk.img nvram.bin config.json; do printf 'fixture\n' > "$5/vm/$file"; done
printf 'pull\n' >> "$FIXTURE/transfers"
printf '{}\n'
SCRIPT
chmod +x "$fixture/bin/miso"
export FIXTURE="$fixture" HOME="$fixture/home" PATH="$fixture/bin:$PATH"
reference="ghcr.io/minimillionaire/test-base@sha256:$(printf '%064d' 1)"
prepare() { /bin/bash "$root/ci/native-parent.sh" "$reference" "$fixture/cache" "$fixture/work" "$fixture/evidence"; }
parent=$(prepare)
[[ $(prepare) == "$parent" && $(wc -l < "$fixture/transfers" | tr -d ' ') == 1 ]] || exit 1
printf 'changed\n' >> "$parent/vm/config.json"
if prepare > "$fixture/rejected.log" 2>&1; then exit 1; fi
[[ $(wc -l < "$fixture/transfers" | tr -d ' ') == 1 ]] || exit 1
mv "$parent/vm" "$fixture/external"
ln -s "$fixture/external" "$parent/vm"
if prepare > "$fixture/rejected.log" 2>&1; then exit 1; fi
[[ $(wc -l < "$fixture/transfers" | tr -d ' ') == 1 && -f "$fixture/external/disk.img" ]] || exit 1
printf 'PASS: pinned parents transfer once; changed or redirected caches fail without redownloading or mutating the source.\n'
receipt="$HOME/.local/share/macos-image/publications/base"
mkdir -p "$receipt" "$fixture/cache-local"
printf '%s\n' "$fixture/external" > "$receipt/source-directory.txt"
stat -f '%i %z %b %.9Fm %.9Fc' "$fixture/external/"{disk.img,nvram.bin,config.json} > "$receipt/source-state.txt"
jq -n --arg reference "$reference" '{reference:$reference,status:"published",anonymousManifestVerified:true,
  anonymousConfigVerified:true,acceptance:{variant:"base"}}' > "$receipt/publication.json"
prepare_local() { /bin/bash "$root/ci/native-parent.sh" "$reference" "$1" "$fixture/work" "$fixture/evidence"; }
copy=$(prepare_local "$fixture/cache-local")
cmp "$fixture/external/disk.img" "$copy/vm/disk.img"
[[ ! "$fixture/external/disk.img" -ef "$copy/vm/disk.img" && $(wc -l < "$fixture/transfers") -eq 1 ]]
jq -e '.source == "local-publication" and .transferredBytes == 0' "$fixture/evidence/parent-download.json" >/dev/null
printf 'mutation\n' >> "$fixture/external/nvram.bin"
prepare_local "$fixture/cache-stale" >/dev/null
[[ $(wc -l < "$fixture/transfers") -eq 2 ]]

source "$root/ci/offline-profile.sh"
profile="$fixture/profile.json"
repo=ghcr.io/minimillionaire/test
export BASE_DIGEST="sha256:$(printf '%064d' 9)" BASE_BUILD="25G72"
cat > "$fixture/bin/oras" <<'SCRIPT'
#!/bin/bash
set -eu
case "$1 $2" in
  "resolve ghcr.io/minimillionaire/test-base:26.6") echo "$BASE_DIGEST" ;;
  "manifest fetch-config")
    [[ "$3" == "ghcr.io/minimillionaire/test-base@$BASE_DIGEST" ]]
    jq -nc --arg build "$BASE_BUILD" '{config:{Labels:{"dev.macos-image.build":$build,"dev.macos-image.version":"26.6","dev.macos-image.variant":"base"}}}' ;;
  *) exit 1 ;;
esac
SCRIPT
chmod +x "$fixture/bin/oras"
jq -n --arg repository "$repo" '{repository:$repository,target:{version:"26.6",build:"25G72"},nativeBase:($repository+"-base:26.6")}' > "$profile"
[[ $(native_base_reference "$profile") == "$repo-base@$BASE_DIGEST" ]]
if BASE_BUILD=25G76 native_base_reference "$profile"; then exit 1; fi
jq '.nativeBase = (.repository + "-base:latest")' "$profile" > "$fixture/wrong-tag.json"
if native_base_reference "$fixture/wrong-tag.json"; then exit 1; fi

config="$root/config/miso/26.6/xcode-27.2.json"
inputs="$root/config/miso/26.6/xcode-27.2-inputs.json"
validate_xcode_requirements "$config" "$inputs"
jq '.runtimes += [.runtimes[0]]' "$inputs" > "$fixture/duplicate.json"
if validate_xcode_requirements "$config" "$fixture/duplicate.json"; then exit 1; fi
jq '.runtimes |= map(select(.platform != "tvOS"))' "$inputs" > "$fixture/missing.json"
if validate_xcode_requirements "$config" "$fixture/missing.json"; then exit 1; fi
printf 'PASS: the Base tag resolves to the expected build and both distinct iOS runtimes are accepted.\n'
