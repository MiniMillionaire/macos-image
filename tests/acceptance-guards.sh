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
grep -Fx 'sw_vers -productVersion returned <27.2>, expected <27.2.1>' "$fixture/log" >/dev/null
export REPORTED_VERSION=27.2.1 REPORTED_BUILD=26B118
if /bin/bash "$root/ci/acceptance/helpers/guest.sh" > "$fixture/log" 2>&1; then exit 1; fi
[[ ! -e "$REACHED_ID" ]] || exit 1
grep -Fx 'sw_vers -buildVersion returned <26B118>, expected <26B131>' "$fixture/log" >/dev/null
export REPORTED_BUILD=26B131
if /bin/bash "$root/ci/acceptance/helpers/guest.sh" > "$fixture/log" 2>&1; then exit 1; fi
[[ -f "$REACHED_ID" ]] || exit 1
grep -Fx 'Could not read id -un' "$fixture/log" >/dev/null
cat > "$fixture/bin/id" <<'SCRIPT'
#!/bin/bash
[[ $1 == -un ]] && echo admin
SCRIPT
cat > "$fixture/bin/sudo" <<'SCRIPT'
#!/bin/bash
[[ "$*" == '-n id -u' ]] && echo 0
SCRIPT
cat > "$fixture/bin/scutil" <<'SCRIPT'
#!/bin/bash
read -r command
[[ $command == 'show State:/Users/ConsoleUser' ]] && printf '<dictionary> {\n  Name : %s\n}\n' "$CONSOLE_USER"
SCRIPT
cat > "$fixture/bin/dseditgroup" <<'SCRIPT'
#!/bin/bash
touch "$REACHED_GROUP"
exit 1
SCRIPT
chmod +x "$fixture/bin/"*
export REACHED_GROUP="$fixture/reached-group" CONSOLE_USER=loginwindow
if /bin/bash "$root/ci/acceptance/helpers/guest.sh" > "$fixture/log" 2>&1; then exit 1; fi
[[ ! -e "$REACHED_GROUP" ]] || exit 1
grep -Fx 'console_user returned <loginwindow>, expected <admin>' "$fixture/log" >/dev/null
export CONSOLE_USER=admin
if /bin/bash "$root/ci/acceptance/helpers/guest.sh" > "$fixture/log" 2>&1; then exit 1; fi
[[ -f "$REACHED_GROUP" ]] || exit 1
printf 'PASS: guest acceptance checks the exact macOS build, SSH user and logged-in console session.\n'

sed -n '/^verify_sip() {$/,/^}$/p' "$root/scripts/guest/verify-image.sh" > "$fixture/verify-sip.sh"
source "$fixture/verify-sip.sh"
csrutil() { printf 'System Integrity Protection status: %s.\n' "$reported_sip"; }
check_sip() {
  local EXPECTED_VERSION=$1 EXPECTED_BUILD=$2 IMAGE_PROFILE=$3 IMAGE_FLAVOR=$4 EXPECTED_GUEST_SIP=$5
  local reported_sip=$6
  verify_sip
  if [[ $reported_sip == enabled ]]; then reported_sip=disabled; else reported_sip=enabled; fi
  if verify_sip >/dev/null 2>&1; then return 1; fi
}
check_sip 27.3 26C62 base slim disabled disabled
check_sip 27.3 26C62 xcode slim '' disabled
check_sip 27.3 26C62 xcode full '' enabled
check_sip 27.3 26C62 base standard '' enabled
check_sip 27.4 26D5036g base standard '' enabled
check_sip 27.4 26D5036g vanilla standard '' enabled
check_sip 26.6.1 25G76 xcode slim '' enabled
check_sip 27.2.1 26B131 base standard '' disabled
printf 'PASS: guest SIP matches the protected image flavor and historical policy.\n'

if [[ $EUID != 0 ]]; then
  export PRIVACY_ARGUMENTS="$fixture/privacy-arguments" PRIVACY_WRAPPER="$fixture/bin/privacy-root"
  cat > "$PRIVACY_WRAPPER" <<'SCRIPT'
#!/bin/bash
printf '%s\n' "$@" > "$PRIVACY_ARGUMENTS"
exit "${PRIVACY_STATUS:-0}"
SCRIPT
  cat > "$fixture/bin/sudo" <<'SCRIPT'
#!/bin/bash
[[ $1 == -n ]] || exit 99
shift
exec "$PRIVACY_WRAPPER" "$@"
SCRIPT
  chmod +x "$PRIVACY_WRAPPER" "$fixture/bin/sudo"
  printf '%s\n' /usr/bin/python3 "$root/ci/acceptance/stock-privacy.py" '/task path/disk.img' > "$fixture/expected-privacy-arguments"
  MISO_ROOT_COMMAND="$PRIVACY_WRAPPER" /bin/bash "$root/ci/acceptance/inspect-privacy.sh" '/task path/disk.img'
  cmp "$PRIVACY_ARGUMENTS" "$fixture/expected-privacy-arguments"
  MISO_ROOT_COMMAND= /bin/bash "$root/ci/acceptance/inspect-privacy.sh" '/task path/disk.img'
  cmp "$PRIVACY_ARGUMENTS" "$fixture/expected-privacy-arguments"
  status=0
  PRIVACY_STATUS=17 MISO_ROOT_COMMAND="$PRIVACY_WRAPPER" /bin/bash "$root/ci/acceptance/inspect-privacy.sh" '/task path/disk.img' || status=$?
  [[ $status == 17 ]]
fi
printf 'PASS: stopped privacy inspection uses the authorized root wrapper or noninteractive sudo and propagates failure.\n'
