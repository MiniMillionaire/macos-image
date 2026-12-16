#!/bin/bash
set -euo pipefail
[[ $(/usr/bin/sw_vers -productVersion) == "$EXPECTED_VERSION" &&
   $(/usr/bin/sw_vers -buildVersion) == "$EXPECTED_BUILD" ]] || exit 1
sip=$(/usr/bin/csrutil status)
authenticated=$(/usr/bin/csrutil authenticated-root status)
case ${EXPECTED_GUEST_SIP:?} in enabled|disabled) ;; *) exit 1 ;; esac
[[ ${sip%.} == "System Integrity Protection status: $EXPECTED_GUEST_SIP" &&
   ${authenticated%.} == 'Authenticated Root status: enabled' ]] || {
  printf '%s\n%s\n' "$sip" "$authenticated" >&2
  exit 1
}
accounts=$(/usr/bin/dscl . -list /Users UniqueID | /usr/bin/awk '$NF >= 500 && $NF < 65534 {print $1}')
[[ "$accounts" == admin && $(/usr/bin/dscl . -read /Users/admin NFSHomeDirectory) == 'NFSHomeDirectory: /Users/admin' ]] || {
  printf 'Unexpected local login accounts or home directory.\n' >&2
  exit 1
}
access=$(/usr/bin/python3 - <<'PYTHON'
from ctypes import CDLL, c_bool

check = CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics").CGPreflightScreenCaptureAccess
check.argtypes = []
check.restype = c_bool
print("true" if check() else "false")
PYTHON
)
[[ "$access" == false ]] || { printf 'Unexpected screen recording access for the SSH probe.\n' >&2; exit 1; }
session=$(/usr/sbin/sysctl -n kern.bootsessionuuid)
/opt/homebrew/bin/jq -cn --arg boot "$session" --arg sip "${sip%.}" \
  '{bootSession:$boot,sipEnabled:($sip == "System Integrity Protection status: enabled"),authenticatedRootEnabled:true,loginUsers:["admin"],sshProbeScreenRecordingAllowed:false}'
