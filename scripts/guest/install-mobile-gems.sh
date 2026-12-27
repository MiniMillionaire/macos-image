#!/usr/bin/env bash
set -euo pipefail
if [[ ${XCODE_PINNED_TOOLS:-false} == true ]]; then
  exec /bin/bash /tmp/install-pinned-xcode-tools.sh gems
fi

eval "$(/opt/homebrew/bin/brew shellenv)"
eval "$(rbenv init - bash)"
compiler=$(ruby -rrbconfig -e 'print RbConfig::CONFIG.fetch("CC")')
if [[ $compiler == /Library/Developer/CommandLineTools/* ]]; then
  export DEVELOPER_DIR=/Library/Developer/CommandLineTools
fi
SDKROOT=$(/usr/bin/xcrun --sdk macosx --show-sdk-path)
export SDKROOT

gem update --system
gem install bundler cocoapods fastlane xcpretty
