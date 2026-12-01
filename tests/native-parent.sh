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
export FIXTURE="$fixture" PATH="$fixture/bin:$PATH"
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
