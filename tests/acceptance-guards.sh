#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
fixture=$(mktemp -d)
trap 'rm -rf "$fixture"' EXIT
mkdir "$fixture/bin"
cat > "$fixture/bin/sw_vers" <<'SCRIPT'
#!/bin/bash
case "$1" in
  -productVersion) printf '%s\n' "$REPORTED_VERSION" ;;
  -buildVersion) printf '%s\n' "$REPORTED_BUILD" ;;
  '') printf 'Fixture macOS\n' ;;
  *) exit 99 ;;
esac
SCRIPT
cat > "$fixture/bin/id" <<'SCRIPT'
#!/bin/bash
touch "$REACHED_ID"
exit 99
SCRIPT
chmod +x "$fixture/bin/"*
export PATH="$fixture/bin:$PATH" EXPECTED_VERSION=27.2.1 EXPECTED_BUILD=26B131 REACHED_ID="$fixture/reached-id"
export REPORTED_VERSION=27.2 REPORTED_BUILD=26B131
if /bin/bash "$root/ci/acceptance/helpers/guest.sh" > "$fixture/log" 2>&1; then exit 1; fi
[[ ! -e "$REACHED_ID" ]] || exit 1
export REPORTED_VERSION=27.2.1 REPORTED_BUILD=26B118
if /bin/bash "$root/ci/acceptance/helpers/guest.sh" > "$fixture/log" 2>&1; then exit 1; fi
[[ ! -e "$REACHED_ID" ]] || exit 1
export REPORTED_BUILD=26B131
if /bin/bash "$root/ci/acceptance/helpers/guest.sh" > "$fixture/log" 2>&1; then exit 1; fi
[[ -f "$REACHED_ID" ]] || exit 1
printf 'PASS: wrong macOS versions and builds fail before guest acceptance continues on the system Bash.\n'
