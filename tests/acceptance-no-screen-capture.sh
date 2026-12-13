#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
paths=(ci .github/workflows scripts/guest/verify-image.sh scripts/configure-screen-sharing-policy.py)
if grep -RnEi '(^|[^a-z0-9_])(screencapture|CGWindowListCreateImage|CGDisplayCreateImage|SCStream|kTCCServiceScreenCapture|VNC_CAPTURE_PATH|recordVideo)([^a-z0-9_]|$)|simctl io .*screenshot' "${paths[@]}"; then
  echo 'Image CI must not capture the display or require screen recording permission.' >&2
  exit 1
fi
node ci/acceptance/tests/xcode-gui.js
