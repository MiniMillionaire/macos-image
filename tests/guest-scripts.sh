#!/usr/bin/env bash
set -euo pipefail

root_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
test_dir=$(mktemp -d)
trap '/bin/rm -rf "$test_dir"' EXIT
mkdir "$test_dir/bin" "$test_dir/state"

cat > "$test_dir/bin/mock" <<'EOF'
#!/bin/bash
set -euo pipefail
case ${0##*/} in
  sw_vers)
    case $1 in
      -productVersion) echo 26.6.2 ;;
      -buildVersion) echo 25G83 ;;
    esac
    ;;
  uname|id|defaults)
    /usr/bin/touch "$MOCK_STATE/unexpected"
    echo arm64
    ;;
  xcode-select|xcrun)
    test -f "$MOCK_STATE/installed" || exit 1
    echo /mock/Developer
    ;;
  softwareupdate)
    case $1 in
      --list)
        if [[ -n ${MOCK_LABEL:-} ]]; then
          printf '* Label: %s\n' "$MOCK_LABEL"
        fi
        ;;
      --install)
        /usr/bin/touch "$MOCK_STATE/install-attempt"
        test -n "${2:-}"
        test "$2" = "$MOCK_LABEL"
        /usr/bin/touch "$MOCK_STATE/installed"
        ;;
    esac
    ;;
  df)
    [[ "$*" == '-k /System/Volumes/Data' ]]
    printf 'Filesystem 1024-blocks Used Available Capacity Mounted\n/dev/disk1 %s 1 1 1%% /System/Volumes/Data\n' "${MOCK_DATA_KIB:-111431618}"
    ;;
  sleep) exit 1 ;;
  diskutil)
    case "$*" in
      'list -plist physical') cat "$MOCK_STATE/layout.plist" ;;
      'info -plist disk0s2'|'info -plist disk0s3')
        offset=${MOCK_SYSTEM_START:-525336576}
        [[ $3 == disk0s2 ]] || offset=${MOCK_RECOVERY_START:-114631314944}
        printf '<plist><dict><key>PartitionMapPartitionOffset</key><integer>%s</integer></dict></plist>\n' "$offset"
        ;;
      'apfs resizeContainer disk0s2 limits -plist')
        size=$(plutil -extract AllDisksAndPartitions.0.Partitions.1.Size raw "$MOCK_STATE/layout.plist")
        printf '<plist><dict><key>Type</key><string>APFSPhysicalStore</string><key>CurrentSize</key><integer>%s</integer><key>ContainerCurrentSize</key><integer>%s</integer></dict></plist>\n' "$size" "${MOCK_CONTAINER_SIZE:-$size}"
        ;;
      'apfs resizeContainer disk0s2 0')
        printf '%s\n' "$*" > "$MOCK_STATE/resize-attempt"
        [[ ${MOCK_RESIZE_STATUS:-0} == 0 ]] || exit 1
        plutil -replace AllDisksAndPartitions.0.Partitions.1.Size -integer "${MOCK_GROWN_SIZE:-114105976832}" "$MOCK_STATE/layout.plist"
        ;;
      *) exit 1 ;;
    esac
    ;;
  sudo)
    if [[ $1 == -n ]]; then
      shift
    fi
    if [[ $1 == softwareupdate || $1 == diskutil ]]; then
      exec "$@"
    fi
    if [[ $1 == fdesetup && $2 == status ]]; then
      echo 'FileVault is Off.'
      exit 0
    fi
    /usr/bin/touch "$MOCK_STATE/unexpected"
    exit 97
    ;;
  sysctl)
    echo mock-boot-session
    ;;
  touch|rm) ;;
esac
EOF
chmod +x "$test_dir/bin/mock"
for command in sw_vers uname id defaults xcode-select xcrun softwareupdate diskutil sudo sysctl touch rm; do
  ln -s mock "$test_dir/bin/$command"
done

export PATH="$test_dir/bin:$PATH"
export MOCK_STATE="$test_dir/state"
export GUEST_USERNAME=admin GUEST_PASSWORD=admin IMAGE_PROFILE=invalid

expect_failure() {
  local status=0
  "$@" > "$test_dir/output" 2>&1 || status=$?
  if [[ $status != 1 || -e "$MOCK_STATE/unexpected" || -e "$MOCK_STATE/install-attempt" ]]; then
    cat "$test_dir/output" >&2
    echo "Expected an immediate failure with status 1; got $status" >&2
    exit 1
  fi
}

for label in 'Command Line Tools for Xcode-16.4' 'Command Line Tools for Xcode 26.6-26.6'; do
  MOCK_LABEL="$label" /bin/bash "$root_dir/scripts/guest/install-command-line-tools.sh" > "$test_dir/output"
  test -f "$MOCK_STATE/installed"
  /bin/rm "$MOCK_STATE/installed" "$MOCK_STATE/install-attempt"
done

expect_failure env MOCK_LABEL= /bin/bash "$root_dir/scripts/guest/install-command-line-tools.sh"
mkdir "$test_dir/home"
MOCK_LABEL='macOS Tahoe 26.7-25G229' HOME="$test_dir/home" \
  SOURCE_VERSION=26.6.2 SOURCE_BUILD=25G83 EXPECTED_VERSION=26.7 EXPECTED_BUILD=25G229 UPDATE_TITLE=Tahoe \
  /bin/bash "$root_dir/scripts/guest/prepare-software-update.sh" > "$test_dir/output"
test "$(cat "$test_dir/home/.macos-image-upgrade-boot-session")" = mock-boot-session
/bin/rm "$test_dir/home/.macos-image-upgrade-boot-session"
expect_failure env MOCK_LABEL= HOME="$test_dir/home" \
  SOURCE_VERSION=26.6.2 SOURCE_BUILD=25G83 EXPECTED_VERSION=26.7 EXPECTED_BUILD=25G229 UPDATE_TITLE=Tahoe \
  /bin/bash "$root_dir/scripts/guest/prepare-software-update.sh"
cat > "$test_dir/layout.plist" <<'PLIST'
<?xml version="1.0"?><plist version="1.0"><dict><key>AllDisksAndPartitions</key><array><dict>
<key>DeviceIdentifier</key><string>disk0</string><key>Size</key><integer>120000000000</integer><key>Partitions</key><array>
<dict><key>Content</key><string>Apple_APFS_ISC</string><key>Size</key><integer>524288000</integer></dict>
<dict><key>Content</key><string>Apple_APFS</string><key>Size</key><integer>44107005952</integer><key>DeviceIdentifier</key><string>disk0s2</string></dict>
<dict><key>DeviceIdentifier</key><string>disk0s3</string><key>Content</key><string>Apple_APFS_Recovery</string><key>Size</key><integer>5368668160</integer></dict>
</array></dict></array></dict></plist>
PLIST
cp "$test_dir/layout.plist" "$MOCK_STATE/layout.plist"
TARGET_DISK_SIZE_GB=120 /bin/bash "$root_dir/scripts/guest/grow-filesystem.sh"
test "$(cat "$MOCK_STATE/resize-attempt")" = 'apfs resizeContainer disk0s2 0'
/bin/rm "$MOCK_STATE/resize-attempt"
TARGET_DISK_SIZE_GB=120 /bin/bash "$root_dir/scripts/guest/grow-filesystem.sh"
test ! -e "$MOCK_STATE/resize-attempt"
ln -s mock "$test_dir/bin/df"
ln -s mock "$test_dir/bin/sleep"
mkdir "$test_dir/upload"
cp "$root_dir/scripts/guest/grow-filesystem.sh" "$test_dir/upload/script_123.sh"
TARGET_DISK_SIZE_GB=120 APFS_RESIZE_ACTION=verify /bin/bash "$test_dir/upload/script_123.sh"
TARGET_DISK_SIZE_GB=120 /bin/bash "$root_dir/scripts/guest/verify-resize.sh"
expect_failure env MOCK_DATA_KIB=104000000 TARGET_DISK_SIZE_GB=120 APFS_RESIZE_ACTION=verify /bin/bash "$test_dir/upload/script_123.sh"
expect_failure env MOCK_DATA_KIB=120000000 TARGET_DISK_SIZE_GB=120 APFS_RESIZE_ACTION=verify /bin/bash "$test_dir/upload/script_123.sh"
expect_failure env MOCK_CONTAINER_SIZE=44107005952 TARGET_DISK_SIZE_GB=120 APFS_RESIZE_ACTION=verify /bin/bash "$test_dir/upload/script_123.sh"
test ! -e "$MOCK_STATE/resize-attempt"
expect_failure env MOCK_CONTAINER_SIZE=44107005952 TARGET_DISK_SIZE_GB=120 /bin/bash "$root_dir/scripts/guest/grow-filesystem.sh"
expect_failure env MOCK_RECOVERY_START=114600000000 TARGET_DISK_SIZE_GB=120 /bin/bash "$root_dir/scripts/guest/grow-filesystem.sh"
test ! -e "$MOCK_STATE/resize-attempt"
cp "$test_dir/layout.plist" "$MOCK_STATE/layout.plist"
expect_failure env TARGET_DISK_SIZE_GB=120 APFS_RESIZE_ACTION=verify /bin/bash "$test_dir/upload/script_123.sh"
test ! -e "$MOCK_STATE/resize-attempt"
/bin/rm "$test_dir/bin/sleep" "$test_dir/bin/df"
expect_failure env MOCK_GROWN_SIZE=45000000000 TARGET_DISK_SIZE_GB=120 /bin/bash "$root_dir/scripts/guest/grow-filesystem.sh"
test -e "$MOCK_STATE/resize-attempt"
/bin/rm "$MOCK_STATE/resize-attempt"
for fault in wrong-size missing-recovery extra-partition extra-disk; do
  cp "$test_dir/layout.plist" "$MOCK_STATE/layout.plist"
  case $fault in
    wrong-size) plutil -replace AllDisksAndPartitions.0.Size -integer 80000000000 "$MOCK_STATE/layout.plist" ;;
    missing-recovery) plutil -replace AllDisksAndPartitions.0.Partitions.2.Content -string Apple_APFS "$MOCK_STATE/layout.plist" ;;
    extra-partition) plutil -insert AllDisksAndPartitions.0.Partitions.3 -json '{"Size":1000000}' "$MOCK_STATE/layout.plist" ;;
    extra-disk) plutil -insert AllDisksAndPartitions.1 -json '{"Size":120000000000}' "$MOCK_STATE/layout.plist" ;;
  esac
  expect_failure env TARGET_DISK_SIZE_GB=120 /bin/bash "$root_dir/scripts/guest/grow-filesystem.sh"
  test ! -e "$MOCK_STATE/resize-attempt"
done
cp "$test_dir/layout.plist" "$MOCK_STATE/layout.plist"
expect_failure env TARGET_DISK_SIZE_GB=120 MOCK_RESIZE_STATUS=1 /bin/bash "$root_dir/scripts/guest/grow-filesystem.sh"
test -e "$MOCK_STATE/resize-attempt"
/bin/rm "$MOCK_STATE/resize-attempt"

python3 - "$root_dir" <<'PY'
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
for template in ("xcode", "upgrade-macos", "update-macos", "resize"):
    content = (root / f"templates/{template}.pkr.hcl").read_text()
    blocks = re.findall(r'  provisioner "shell" \{.*?\n  \}', content, re.S)
    actions = []
    for block in blocks:
        if "APFS_RESIZE_ACTION=" in block:
            assert re.search(r'script\s*= "scripts/guest/grow-filesystem.sh"', block), template
            assert "TARGET_DISK_SIZE_GB=" in block, template
            actions.append(re.search(r'APFS_RESIZE_ACTION=(grow|verify)"', block).group(1))
    assert actions == (["verify"] if template == "resize" else ["grow", "verify"]), template
PY

for script in configure-vanilla.sh prepare-native.sh; do
  expect_failure env EXPECTED_VERSION=0 EXPECTED_BUILD=25G83 /bin/bash "$root_dir/scripts/guest/$script"
  expect_failure env EXPECTED_VERSION=26.6.2 EXPECTED_BUILD=invalid /bin/bash "$root_dir/scripts/guest/$script"
done
expect_failure env IMAGE_PROFILE=vanilla EXPECTED_VERSION=0 EXPECTED_BUILD=25G83 /bin/bash "$root_dir/scripts/guest/verify-image.sh"
expect_failure env IMAGE_PROFILE=vanilla EXPECTED_VERSION=26.6.2 EXPECTED_BUILD=invalid /bin/bash "$root_dir/scripts/guest/verify-image.sh"

source "$root_dir/scripts/guest/post-upgrade/sequoia-15.sh"
verify_post_upgrade_setup() { return 0; }
EXPECTED_VERSION=15.7.7 EXPECTED_BUILD=24G720 verify_running_post_upgrade_setup
for target in '15.7.8 24G730' '15.7.7 invalid'; do
  read -r EXPECTED_VERSION EXPECTED_BUILD <<< "$target"
  if verify_running_post_upgrade_setup; then
    echo "Unexpected running Setup Assistant allowance for $target" >&2
    exit 1
  fi
done
/usr/bin/python3 -B - "$root_dir" "$test_dir" <<'PYTHON'
import os
import runpy
import subprocess
import sys
from pathlib import Path

root, temp = map(Path, sys.argv[1:])
usage = runpy.run_path(str(root / "scripts/guest/verify-installed-xcode.py"))["compression_usage"]
bundle = temp / "Xcode.app"
bundle.mkdir()
assert usage(bundle)["compressedFiles"] == 0
source = temp / "source"
source.write_bytes(b"abcd" * 524288)
target = bundle / "tool"
subprocess.run(["/usr/bin/ditto", "--hfsCompression", "--noclone", source, target], check=True)
os.link(target, bundle / "hardlink")
(bundle / "symlink").symlink_to(source)
before = target.stat()
result = usage(bundle)
assert result["files"] == result["compressedFiles"] == 1
assert result["compressedAllocatedBytes"] < result["compressedLogicalBytes"] == source.stat().st_size
assert before.st_ino == target.stat().st_ino and before.st_mtime_ns == target.stat().st_mtime_ns
PYTHON

printf 'Guest script checks passed with %s\n' "$(/bin/bash --version | head -1)"
