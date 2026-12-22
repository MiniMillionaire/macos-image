#!/bin/bash
set -euo pipefail
test "$(sw_vers -productVersion)" = "$EXPECTED_VERSION"
test "$(sw_vers -buildVersion)" = "$EXPECTED_BUILD"
test "$(sudo -n fdesetup status)" = 'FileVault is Off.'
test ! -e "$HOME/.macos-image-repair-boot"
shopt -s nullglob
existing=(/Applications/Install\ macOS\ *.app)
(( ${#existing[@]} == 0 ))
if ! sudo -n /usr/sbin/softwareupdate --fetch-full-installer --full-installer-version "$EXPECTED_VERSION"; then
  installer_cache="$HOME/Library/Caches/macos-image-recovery-installer"
  /usr/bin/python3 /tmp/macos-image-fetch-recovery-installer.py \
    "$EXPECTED_VERSION" "$EXPECTED_BUILD" "$installer_cache"
  sudo -n /usr/sbin/installer -pkg "$installer_cache/InstallAssistant.pkg" -target /
  cp "$installer_cache/receipt.json" "$HOME/.macos-image-recovery-installer.json"
  rm "$installer_cache/InstallAssistant.pkg"
fi
installers=(/Applications/Install\ macOS\ *.app)
(( ${#installers[@]} == 1 ))
app=${installers[0]}
test -x "$app/Contents/Resources/startosinstall"
/usr/bin/codesign --verify --strict -R='anchor apple' "$app/Contents/Resources/startosinstall"
mount_dir=$(mktemp -d /tmp/slim-install-manifest.XXXXXX)
hdiutil attach "$app/Contents/SharedSupport/SharedSupport.dmg" -readonly -nobrowse -mountpoint "$mount_dir" -quiet
trap 'hdiutil detach "$mount_dir" -quiet && rmdir "$mount_dir"' EXIT
count=0
while IFS= read -r f; do
  version=$(plutil -extract OSVersion raw "$f" 2>/dev/null) || continue
  test "$version" = "$EXPECTED_VERSION"
  test "$(plutil -extract Build raw "$f")" = "$EXPECTED_BUILD"
  count=$((count+1))
done < <(find "$mount_dir" -type f -name '*.json')
((count > 0))
printf 'Verified %d installer manifests for macOS %s (%s)\n' "$count" "$EXPECTED_VERSION" "$EXPECTED_BUILD"
hdiutil detach "$mount_dir" -quiet
rmdir "$mount_dir"
trap - EXIT
sysctl -n kern.bootsessionuuid > "$HOME/.macos-image-repair-boot"
printf '%s\n' "$GUEST_PASSWORD" | sudo -n "$app/Contents/Resources/startosinstall" \
  --agreetolicense --forcequitapps --rebootdelay 5 --user "$GUEST_USERNAME" --stdinpass
