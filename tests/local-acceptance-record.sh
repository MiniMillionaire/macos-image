#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
fixture=$(cd "$(mktemp -d)" && pwd -P)
trap 'rm -rf "$fixture"' EXIT
mkdir -p "$fixture/ci/acceptance" "$fixture/work/evidence" "$fixture/work/tart/vms/source" "$fixture/home"
cp "$root/ci/acceptance/"{record-local.sh,two-boot.jq} "$fixture/ci/acceptance/"
printf '#!/bin/bash\nexit 0\n' > "$fixture/ci/acceptance/record.sh"
cat > "$fixture/ci/publish-local-image.sh" <<'SCRIPT'
#!/bin/bash
[[ ${REJECT_PUBLICATION:-false} == false ]] || exit 42
[[ "$1" == --check ]] || exit 1
[[ -f "$HOME/.local/share/macos-image/publications/$LOCAL_PUBLICATION/source-state.txt" ]] || exit 1
SCRIPT
export HOME="$fixture/home" ACCEPTANCE_WORKSPACE="$fixture/work" LOCAL_PUBLICATION=test-record
export IMAGE_TYPE=base MISO_VERSION=0.5.20 PUBLICATION_TAG=26.7.1 IMAGE_PRERELEASE=false
for name in disk.img nvram.bin config.json; do printf '%s\n' "$name" > "$ACCEPTANCE_WORKSPACE/tart/vms/source/$name"; done
snapshot() { stat -f '%i %z %b %.9Fm %.9Fc' "$ACCEPTANCE_WORKSPACE/tart/vms/source/"{disk.img,nvram.bin,config.json}; }
snapshot > "$ACCEPTANCE_WORKSPACE/evidence/prepared-source-state.txt"
printf '{}\n' > "$ACCEPTANCE_WORKSPACE/evidence/disk-shrink.json"
cat > "$ACCEPTANCE_WORKSPACE/evidence/acceptance.json" <<'JSON'
{"variant":"base","runtime":{"exitCode":0,"manualGuestRepair":false,"authenticationVerified":true,
"bootEvents":{"acceptance":2},"checks":["health-boot-1","health-boot-2","original-requirements","compile",
"health","final-desktop","credential-rotation-before-cold-boot","credential-rotation-after-cold-boot","base-tools","accessibility-layout","safari","remote-authentication"]}}
JSON
record() { /bin/bash "$fixture/ci/acceptance/record-local.sh"; }
directory="$HOME/.local/share/macos-image/publications/$LOCAL_PUBLICATION"
printf 'changed\n' >> "$ACCEPTANCE_WORKSPACE/tart/vms/source/config.json"
if record > "$fixture/rejected.log" 2>&1; then exit 1; fi
[[ ! -e "$directory" ]] || exit 1
snapshot > "$ACCEPTANCE_WORKSPACE/evidence/prepared-source-state.txt"
cp "$ACCEPTANCE_WORKSPACE/evidence/acceptance.json" "$fixture/accepted.json"
for invalid in '.runtime.exitCode = 1' '.runtime.manualGuestRepair = true' \
  '.runtime.bootEvents.acceptance = 1' \
  '.runtime.checks -= ["credential-rotation-after-cold-boot"]' \
  '.runtime.authenticationVerified = false' \
  '.runtime.checks -= ["remote-authentication"]' \
  '.runtime.checks -= ["accessibility-layout"]'; do
  jq "$invalid" "$fixture/accepted.json" > "$ACCEPTANCE_WORKSPACE/evidence/acceptance.json"
  if record > "$fixture/rejected.log" 2>&1; then exit 1; fi
  [[ ! -e "$directory" && -f "$ACCEPTANCE_WORKSPACE/tart/vms/source/disk.img" ]] || exit 1
done
cp "$fixture/accepted.json" "$ACCEPTANCE_WORKSPACE/evidence/acceptance.json"
export REJECT_PUBLICATION=true
if record > "$fixture/rejected.log" 2>&1; then exit 1; fi
[[ ! -e "$directory" ]] || exit 1
[[ $(find "$(dirname "$directory")" -mindepth 1 -maxdepth 1 | wc -l | tr -d ' ') == 0 ]] || exit 1
unset REJECT_PUBLICATION
record
[[ -f "$directory/acceptance.json" && -f "$directory/source-state.txt" ]] || exit 1
cmp "$directory/source-state.txt" "$ACCEPTANCE_WORKSPACE/evidence/prepared-source-state.txt"
jq -e '.reviewMethod == "automated-functional-acceptance" and .prerelease == false' "$directory/acceptance.json" >/dev/null
printf 'PASS: changed sources and incomplete acceptance cannot be published, and rejected records leave no partial state.\n'
