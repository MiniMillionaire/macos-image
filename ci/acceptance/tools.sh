#!/bin/bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd -P)
work=${ACCEPTANCE_WORKSPACE:?}
[[ -d "$work/tools" && -d "$work/evidence" ]] || exit 1
gh release download "$TART_VERSION" --repo cirruslabs/tart --pattern tart.tar.gz --dir "$work/tools"
tar -xzf "$work/tools/tart.tar.gz" -C "$work/tools"
rm "$work/tools/tart.tar.gz"
codesign --verify --deep --strict "$work/tools/tart.app"
"$work/tools/tart.app/Contents/MacOS/tart" --version >> "$work/evidence/host.txt"
openssl=$(brew --prefix openssl@3)
clang -O2 -Wno-deprecated-declarations -I"$openssl/include" -L"$openssl/lib" \
  "$root/ci/acceptance/helpers/vnc-smoke.c" -lcrypto -o "$work/tools/vnc-smoke"
