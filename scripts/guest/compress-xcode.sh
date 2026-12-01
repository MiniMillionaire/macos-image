#!/bin/bash
set -euo pipefail
[[ "$XCODE_VERSION" =~ ^[0-9]+([.][0-9]+)*$ ]] || exit 1
application="/Applications/Xcode_$XCODE_VERSION.app"
compressed="/Applications/.Xcode_$XCODE_VERSION.compressed.app"
previous="/Applications/.Xcode_$XCODE_VERSION.before-compression.app"
[[ $(xcode-select -p) == "$application/Contents/Developer" && ! -e "$compressed" && ! -e "$previous" ]] || exit 1
sudo -n ditto --hfsCompression --noclone "$application" "$compressed"
codesign --verify --deep --strict --ignore-resources "$compressed"
sudo -n mv "$application" "$previous"
sudo -n mv "$compressed" "$application"
sudo -n rm -r "$previous"
