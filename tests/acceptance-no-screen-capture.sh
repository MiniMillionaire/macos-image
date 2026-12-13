#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
paths=(ci .github/workflows scripts/guest/verify-image.sh scripts/configure-screen-sharing-policy.py)
if grep -RnEi '(^|[^a-z0-9_])(screencapture|CGWindowListCreateImage|CGDisplayCreateImage|SCStream|CGRequestScreenCaptureAccess|VNC_CAPTURE_PATH|recordVideo)([^a-z0-9_]|$)|simctl io .*screenshot' "${paths[@]}" | grep -Ev '^ci/(stock-policy-migration|acceptance/stock-privacy)[.]py:[0-9]+:SCREEN_RECORDING_POLICY = "ScreenCapture"$'; then
  echo 'Image CI must not capture the display or require screen recording permission.' >&2
  exit 1
fi
if grep -RnEi 'kTCCServiceScreenCapture' "${paths[@]}" | grep -Ev '^ci/acceptance/stock-privacy[.]py:[0-9]+: *\("kTCCServiceScreenCapture",\)\)[.]fetchone\(\)$'; then
  echo 'A screen recording permission identifier appeared outside the read-only audit.' >&2
  exit 1
fi
node ci/acceptance/tests/xcode-gui.js
