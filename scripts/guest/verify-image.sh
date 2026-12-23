#!/usr/bin/env bash
set -euo pipefail

verify_desktop() {
  local desktop_timeout_seconds=120
  local desktop_settle_seconds=30
  local deadline=$((SECONDS + desktop_timeout_seconds))
  local guest_uid
  guest_uid=$(id -u "$GUEST_USERNAME")
  while true; do
    console_user=$(printf 'show State:/Users/ConsoleUser\n' | scutil | awk '$1 == "Name" { print $3; exit }')
    if [[ "$console_user" == "$GUEST_USERNAME" ]] &&
      pgrep -u "$guest_uid" -x Finder >/dev/null &&
      pgrep -u "$guest_uid" -x Dock >/dev/null; then
      break
    fi
    (( SECONDS < deadline )) || { echo 'The desktop did not start' >&2; exit 1; }
    sleep 5
  done
  sleep "$desktop_settle_seconds"
  pgrep -u "$guest_uid" -x Finder >/dev/null
  pgrep -u "$guest_uid" -x Dock >/dev/null
  ! pgrep -x 'Setup Assistant' >/dev/null || { echo 'Setup Assistant is still running' >&2; exit 1; }
  osascript -l JavaScript - "$GUEST_USERNAME" "${ALLOW_NOTIFICATION_CENTER:-false}" <<'JAVASCRIPT'
ObjC.import("AppKit");
ObjC.import("CoreGraphics");

function describeWindows(windows) {
    return JSON.stringify(windows.map(function(window) {
        return {owner: window.kCGWindowOwnerName, pid: window.kCGWindowOwnerPID,
                layer: window.kCGWindowLayer, bounds: window.kCGWindowBounds, alpha: window.kCGWindowAlpha};
    }));
}

function run(arguments) {
    var options = $.kCGWindowListOptionOnScreenOnly | $.kCGWindowListExcludeDesktopElements;
    var menuLevel = Number($.CGWindowLevelForKey($.kCGMainMenuWindowLevelKey));
    var dockLevel = Number($.CGWindowLevelForKey($.kCGDockWindowLevelKey));
    var statusLevel = Number($.CGWindowLevelForKey($.kCGStatusWindowLevelKey));
    var statusOwners = ["Control Center", "Spotlight", "SystemUIServer", "TextInputMenuAgent"];
    for (var attempt = 0; ; attempt++) {
        var session = ObjC.deepUnwrap(ObjC.castRefToObject($.CGSessionCopyCurrentDictionary()));
        if (session.kCGSSessionUserNameKey !== arguments[0] ||
            !session.kCGSSessionOnConsoleKey || !session.kCGSessionLoginDoneKey ||
            session.CGSSessionScreenIsLocked) {
            throw new Error("The desktop session is not logged in and unlocked");
        }
        var windows = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(options, $.kCGNullWindowID)));
        var running = $.NSWorkspace.sharedWorkspace.runningApplications;
        for (var index = 0; index < running.count; index++) {
            var application = running.objectAtIndex(index);
            if (Number(application.activationPolicy) === 0 &&
                ObjC.unwrap(application.bundleIdentifier) !== "com.apple.finder") {
                var pid = Number(application.processIdentifier);
                var owned = windows.filter(function(window) { return window.kCGWindowOwnerPID === pid; });
                throw new Error("Unexpected desktop application: " + ObjC.unwrap(application.localizedName) +
                                "; windows: " + describeWindows(owned));
            }
        }
        var visible = windows.filter(function(window) {
            if (window.kCGWindowAlpha <= 0) return false;
            var owner = window.kCGWindowOwnerName;
            var name = window.kCGWindowName || "";
            var level = window.kCGWindowLayer;
            if (owner === "Window Server" && level === menuLevel) return false;
            if (owner === "Dock" && (level === dockLevel || name.indexOf("Wallpaper-") === 0)) return false;
            return level !== statusLevel || statusOwners.indexOf(owner) === -1;
        });
        if (!visible.length) return "Verified clean desktop: logged in, unlocked, and no application windows";
        if (arguments[1] === "true" && visible.length === 1 &&
            visible[0].kCGWindowOwnerName === "Notification Center") {
            return "Verified desktop with one permitted Notification Center window: " + JSON.stringify(visible[0]);
        }
        if (attempt === 10 || !visible.every(function(window) { return window.kCGWindowOwnerName === "Window Server"; })) {
            throw new Error("Unexpected desktop windows: " + describeWindows(visible));
        }
        if (attempt === 0) console.log("Waiting for Window Server windows to clear: " + describeWindows(visible));
        delay(2);
    }
}
JAVASCRIPT
}

verify_vanilla() {
  test "$(sw_vers -productVersion)" = "$EXPECTED_VERSION"
  test "$(sw_vers -buildVersion)" = "$EXPECTED_BUILD"
  test "$(uname -m)" = arm64
  filevault_status=$(sudo -n fdesetup status)
  [[ "$filevault_status" == 'FileVault is Off.' ]] || { echo "Unexpected FileVault status: $filevault_status" >&2; exit 1; }
  [[ -e /var/db/.AppleSetupDone ]] || { echo 'Setup Assistant is incomplete' >&2; exit 1; }
  id "$GUEST_USERNAME" >/dev/null
  real_name=$(dscl . -read "/Users/$GUEST_USERNAME" RealName | sed -E 's/^RealName:[[:space:]]*//; /^[[:space:]]*$/d; s/^[[:space:]]*//')
  [[ "$real_name" == "$GUEST_USERNAME" ]] || { echo "Unexpected full name: $real_name" >&2; exit 1; }
  locale=$(defaults read -g AppleLocale)
  [[ "$locale" == en_US ]] || { echo "Unexpected locale: $locale" >&2; exit 1; }
  languages=$(defaults read -g AppleLanguages | tr -d '[:space:](),"')
  [[ "$languages" == en-US ]] || { echo "Unexpected languages: $languages" >&2; exit 1; }
  keyboard_layout=$(defaults export com.apple.HIToolbox - | plutil -extract AppleEnabledInputSources.0."KeyboardLayout Name" raw -)
  [[ "$keyboard_layout" == 'U.S.' || "$keyboard_layout" == ABC ]] || { echo "Unexpected keyboard layout: $keyboard_layout" >&2; exit 1; }
  timezone=$(readlink /etc/localtime)
  [[ "$timezone" == /var/db/timezone/zoneinfo/GMT ]] || { echo "Unexpected time zone: $timezone" >&2; exit 1; }
  if pgrep -x VoiceOver >/dev/null; then
    echo "VoiceOver is still running" >&2
    exit 1
  fi
  gatekeeper_status=$(spctl --status 2>&1 || true)
  [[ "$gatekeeper_status" == 'assessments disabled' ]] || { echo "Unexpected Gatekeeper status: $gatekeeper_status" >&2; exit 1; }
  verify_desktop
  developer_dir=$(xcode-select -p)
  test -d "$developer_dir"
  xcrun --find clang
  printf 'Verified macOS %s (%s): user=%s, full name=%s, locale=%s, language=%s, keyboard=%s, timezone=GMT, automatic login=%s, Gatekeeper=%s\n' \
    "$EXPECTED_VERSION" "$EXPECTED_BUILD" "$GUEST_USERNAME" "$real_name" "$locale" "$languages" "$keyboard_layout" "$console_user" "$gatekeeper_status"
  sudo -n true
}

verify_sip() {
  local expected_sip=${EXPECTED_GUEST_SIP:-} sip
  if [[ -z "$expected_sip" ]]; then
    case "$EXPECTED_VERSION/$EXPECTED_BUILD/$IMAGE_PROFILE/${IMAGE_FLAVOR:-standard}" in
      27.3/26C62/xcode/slim|27.3.1/26C91/xcode/slim|27.4/26D5036g/xcode/slim) expected_sip=disabled ;;
      26.6/25G72/*|26.6.1/25G76/*|27.3/26C62/*|27.3.1/26C91/*|27.4/26D5036g/*) expected_sip=enabled ;;
    esac
  fi
  sip=$(csrutil status)
  case "$expected_sip" in
    enabled|disabled) [[ ${sip%.} == "System Integrity Protection status: $expected_sip" ]] ;;
    '') grep -F disabled <<< "$sip" >/dev/null ;;
    *) return 1 ;;
  esac || { printf '%s\n' "$sip" >&2; return 1; }
}

verify_base() {
  source "$HOME/.zprofile"
  test -d /Users/runner
  test -f "$HOME/.ssh/known_hosts"
  test -x "$HOME/actions-runner/run.sh"
  for tool in brew git gh jq node npm pnpm rbenv tart-guest-agent yarn; do
    command -v "$tool" >/dev/null
  done
  verify_sip
  sudo launchctl print system/dev.macos-image.tart-guest-daemon >/dev/null
}

verify_slim() {
  if mount | grep -Fq /System/Volumes/Preboot/Cryptexes/Rosetta; then
    echo 'Rosetta Cryptex is mounted' >&2
    exit 1
  fi
  if [[ ${BASE_SECURITY_PROFILE:-legacy} == stock-protections-no-screen-recording ]]; then
    if pkgutil --pkg-info com.apple.pkg.RosettaUpdateAuto >/dev/null 2>&1 || [[ -e /Library/Apple/usr/libexec/oah/libRosettaRuntime ]]; then
      echo 'Rosetta is installed' >&2
      exit 1
    fi
    return
  fi
  set +e
  /usr/bin/arch -x86_64 /usr/bin/true >/dev/null 2>&1
  x86_status=$?
  set -e
  if [[ "$x86_status" -eq 0 ]]; then
    echo 'Rosetta can still execute x86_64 binaries' >&2
    exit 1
  fi
}

verify_slim_xcode() {
  sdks=$(xcodebuild -showsdks)
  grep -F 'iOS SDKs:' <<< "$sdks" >/dev/null
  grep -F 'watchOS SDKs:' <<< "$sdks" >/dev/null
  if grep -Eiq 'tvOS|appletv|visionOS|xros' <<< "$sdks"; then
    echo 'Excluded Xcode platform is installed' >&2
    exit 1
  fi
  xcrun --sdk iphoneos --show-sdk-path >/dev/null
  xcrun --sdk watchos --show-sdk-path >/dev/null
  xcrun simctl list runtimes -j | python3 -c '
import json
import sys

names = [item["name"] for item in json.load(sys.stdin)["runtimes"] if item.get("isAvailable", True)]
assert any(name.startswith("iOS ") for name in names), names
assert any(name.startswith("watchOS ") for name in names), names
assert not any(name.startswith(("tvOS ", "visionOS ")) for name in names), names
'
}

case "$IMAGE_PROFILE" in
  vanilla) verify_vanilla ;;
  sip)
    test "$(uname -m)" = arm64
    csrutil status | grep -F disabled >/dev/null
    ;;
  base)
    verify_vanilla
    verify_base
    ;;
  xcode)
    verify_vanilla
    verify_base
    test -n "$EXPECTED_XCODE_VERSION"
    test "$(xcode-select -p)" = "/Applications/Xcode_$EXPECTED_XCODE_VERSION.app/Contents/Developer"
    for tool in xcodebuild xcodes flutter sdkmanager tuist; do
      command -v "$tool" >/dev/null
    done
    xcodebuild -version | grep -Fx "Xcode $EXPECTED_XCODE_VERSION"
    tuist version
    flutter doctor
    ;;
  *)
    echo "Unknown image profile: $IMAGE_PROFILE" >&2
    exit 1
    ;;
esac

case "${IMAGE_FLAVOR:-standard}" in
  standard) ;;
  slim)
    verify_slim
    [[ "$IMAGE_PROFILE" != xcode ]] || verify_slim_xcode
    ;;
  *) echo "Unknown image flavor: $IMAGE_FLAVOR" >&2; exit 1 ;;
esac

printf 'Verified image profile: %s\n' "$IMAGE_PROFILE"
boot_session=$(sysctl -n kern.bootsessionuuid)
[[ "$boot_session" =~ ^[0-9A-Fa-f-]{36}$ ]] || { echo 'Missing boot session ID' >&2; exit 1; }
printf 'Boot session: %s\n' "$boot_session"
