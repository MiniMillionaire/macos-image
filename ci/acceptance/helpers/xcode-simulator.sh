#!/bin/bash
set -euo pipefail
source "$HOME/.zprofile"
select_device_type() {
  jq -er --arg runtime "$1" --arg prefix "$2" '
    .runtimes[] | select(.identifier == $runtime and .isAvailable == true) |
    if (.supportedDeviceTypes | type) != "array" then
      error("Runtime does not report supported device types: \($runtime)")
    else
      [.supportedDeviceTypes[].identifier | select(startswith($prefix))] | sort |
      first // error("No supported device matches \($prefix) in \($runtime)")
    end'
}
configuration=/private/tmp/offline-xcode-config.json
xcode_version=$(jq -er .configuration.version "$configuration")
platform=${MISO_SIMULATOR_PLATFORM:?}
case "$platform" in
  ios) runtime=iOS; platform_name=iOS; device=iPhone ;;
  watchos) runtime=watchOS; platform_name=watchOS; device=Apple-Watch ;;
  tvos) runtime=tvOS; platform_name=tvOS; device=Apple-TV ;;
  visionos) runtime=xrOS; platform_name=visionOS; device=Apple-Vision ;;
  *) exit 64 ;;
esac
build=${MISO_SIMULATOR_BUILD:?}
version=$(jq -er --arg platform "$platform_name" --arg build "$build" \
  '[.runtimes[] | select(.platform == $platform and .build == $build)] |
    if length == 1 then .[0].version else error("Ambiguous runtime requirement") end' "$configuration")
prefix="com.apple.CoreSimulator.SimRuntime.$runtime-${version//./-}"
report=$(xcrun simctl list runtimes --json)
identifier=$(printf '%s\n' "$report" | jq -er --arg prefix "$prefix" --arg build "$build" --arg version "$version" \
  '[.runtimes[] | select((.identifier == $prefix or (.identifier | startswith($prefix + "-"))) and
    .version == $version and .buildversion == $build and .isAvailable == true)] |
    if length == 1 then .[0].identifier else error("Missing or duplicate runtime build") end')
type=$(jq -r --arg platform "$platform_name" --arg build "$build" \
  '.runtimes[] | select(.platform == $platform and .build == $build) | .deviceType // empty' "$configuration")
if [[ -n "$type" ]]; then
  printf '%s\n' "$report" | jq -e --arg identifier "$identifier" --arg type "$type" \
    '.runtimes[] | select(.identifier == $identifier) | any(.supportedDeviceTypes[]; .identifier == $type)' >/dev/null
else
  type=$(printf '%s\n' "$report" | select_device_type "$identifier" "com.apple.CoreSimulator.SimDeviceType.$device")
fi
printf 'SIM_DEVICE_TYPE=%s RUNTIME=%s BUILD=%s\n' "$type" "$identifier" "$build"
printf "SIM_EVENT=create PLATFORM=%s TIME=%s\n" "$platform" "$(date -u +%FT%TZ)"
name="MISO-$platform-$(uuidgen)"
udid=$(xcrun simctl create "$name" "$type" "$identifier")
[[ "$udid" =~ ^[0-9A-F-]{36}$ ]] || exit 1
finish() {
  result=$?
  trap - EXIT
  printf "SIM_EVENT=shutdown UDID=%s TIME=%s\n" "$udid" "$(date -u +%FT%TZ)"
  xcrun simctl shutdown "$udid" || result=1
  printf "SIM_EVENT=delete UDID=%s TIME=%s\n" "$udid" "$(date -u +%FT%TZ)"
  xcrun simctl delete "$udid" || result=1
  if [[ -n "${work:-}" ]]; then rm -rf "$work"; fi
  exit "$result"
}
trap finish EXIT
if [[ ${BASE_SECURITY_PROFILE:-legacy} == legacy ]]; then
  open "/Applications/Xcode_$xcode_version.app/Contents/Applications/DeviceHub.app"
fi
xcrun simctl boot "$udid"
/usr/bin/perl -e 'alarm 300; exec @ARGV' xcrun simctl bootstatus "$udid" -b
xcrun simctl list devices --json | jq -e --arg runtime "$identifier" --arg udid "$udid" '[.devices[$runtime][]|select(.udid == $udid and .state == "Booted" and .isAvailable == true)]|length == 1'
printf 'SIMULATOR=%s BUILD=%s DEVICE=%s UDID=%s BOOT=passed\n' "$identifier" "$build" "$type" "$udid"
work=$(mktemp -d /private/tmp/miso-simulator-probe.XXXXXXXX)
case "$work" in /private/tmp/miso-simulator-probe.*) ;; *) exit 64 ;; esac
case "$platform" in
 ios) sdk=iphonesimulator; target=arm64-apple-ios${version}-simulator ;;
 watchos) sdk=watchsimulator; target=arm64-apple-watchos${version}-simulator ;;
 tvos) sdk=appletvsimulator; target=arm64-apple-tvos${version}-simulator ;;
 visionos) sdk=xrsimulator; target=arm64-apple-xros${version}-simulator ;;
esac
cat > "$work/probe.m" <<'OBJC'
#import <Foundation/Foundation.h>
int main(int argc, const char **argv) {
    @autoreleasepool {
        NSArray<NSNumber *> *values = @[@6, @7];
        int answer = values[0].intValue * values[1].intValue;
        if (answer != 42 || ![NSJSONSerialization isValidJSONObject:values]) return 1;
        NSData *encoded = [NSJSONSerialization dataWithJSONObject:values options:0 error:NULL];
        if (!encoded || ![[NSJSONSerialization JSONObjectWithData:encoded options:0 error:NULL] isEqual:values]) return 2;
        if (argc != 2) return 3;
        NSString *runtimeRoot = NSProcessInfo.processInfo.environment[@"SIMULATOR_ROOT"];
        if (!runtimeRoot) return 4;
        NSString *versionPath = [runtimeRoot stringByAppendingPathComponent:@"System/Library/CoreServices/SystemVersion.plist"];
        NSData *versionData = [NSData dataWithContentsOfFile:versionPath];
        if (!versionData) return 5;
        NSDictionary *system = [NSPropertyListSerialization propertyListWithData:versionData options:NSPropertyListImmutable format:NULL error:NULL];
        if (![system isKindOfClass:NSDictionary.class]) return 6;
        NSString *runtimeBuild = system[@"ProductBuildVersion"];
        if (![runtimeBuild isEqualToString:[NSString stringWithUTF8String:argv[1]]]) return 7;
        printf("SIM_RUNTIME_BUILD=%s\n", runtimeBuild.UTF8String);
        puts("SIM_EXEC_PASSED=42 FOUNDATION_JSON=passed");
    }
    return 0;
}
OBJC
xcrun --sdk "$sdk" clang --target="$target" -isysroot "$(xcrun --sdk "$sdk" --show-sdk-path)" -Wall -Werror -fobjc-arc -framework Foundation "$work/probe.m" -o "$work/probe"
codesign --force --sign - "$work/probe"
xcrun simctl spawn "$udid" "$work/probe" "$build"
sleep 20
printf 'SIM_CONTEXT_BEGIN=%s UDID=%s TIME=%s\n' "$platform" "$udid" "$(date -u +%FT%TZ)"
xcrun simctl spawn "$udid" log show --last 5m --style json --info --debug --predicate '(process == "corespotlightd" OR process == "itunescloudd" OR process == "backboardd" OR process == "AppIntentsLiveEntityService" OR process == "UsageTrackingAgent") AND (messageType == error OR messageType == fault OR eventMessage CONTAINS[c] "exception" OR eventMessage CONTAINS[c] "Terminating" OR eventMessage CONTAINS[c] "audio settings")'
printf 'SIM_CONTEXT_END=%s\n' "$platform"
