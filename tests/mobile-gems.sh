#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd -P)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

check_compiler() (
  local mock_compiler=$1 expected=$2
  export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
  export SDKROOT=/previous/sdk
  function /opt/homebrew/bin/brew { :; }
  rbenv() { :; }
  ruby() { printf '%s\n' "$mock_compiler"; }
  function /usr/bin/xcrun {
    [[ $* == '--sdk macosx --show-sdk-path' ]]
    printf '%s/SDKs/MacOSX.sdk\n' "$DEVELOPER_DIR"
  }
  gem() {
    [[ $DEVELOPER_DIR == "$expected" && $SDKROOT == "$expected/SDKs/MacOSX.sdk" ]]
    printf '%s\n' "$*" >> "$work/commands"
  }
  : > "$work/commands"
  # shellcheck source=scripts/guest/install-mobile-gems.sh
  source "$root/scripts/guest/install-mobile-gems.sh"
  [[ $(cat "$work/commands") == $'update --system\ninstall bundler cocoapods fastlane xcpretty' ]]
)

check_compiler '/Library/Developer/CommandLineTools/usr/bin/clang -target arm64-apple-macos26.0' /Library/Developer/CommandLineTools
check_compiler 'clang -target arm64-apple-macos26.0' /Applications/Xcode.app/Contents/Developer
