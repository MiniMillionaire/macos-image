#!/usr/bin/env bash
set -euo pipefail

history='/Library/Application Support/CrashReporter/DiagnosticMessagesHistory.plist'
if ! sudo -n test -e "$history"; then
  sudo -n install -d -m 755 "$(dirname "$history")"
  sudo -n defaults write "${history%.plist}" AutoSubmit -bool false
  sudo -n defaults write "${history%.plist}" ThirdPartyDataSubmit -bool false
fi
sudo -n plutil -lint "$history" >/dev/null
