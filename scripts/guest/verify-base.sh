#!/usr/bin/env bash
set -euo pipefail

source "$HOME/.zprofile"
test -d /Users/runner
test -f "$HOME/.ssh/known_hosts"
test -x "$HOME/actions-runner/run.sh"
for tool in brew git gh jq node npm pnpm rbenv tart-guest-agent yarn; do
  command -v "$tool" >/dev/null
done
case "$(sw_vers -productVersion)/$(sw_vers -buildVersion)" in
  26.6/25G72|26.6.1/25G76|27.3/26C62|27.3.1/26C91)
    sip=$(csrutil status)
    [[ ${sip%.} == 'System Integrity Protection status: enabled' ]] || { printf '%s\n' "$sip" >&2; exit 1; } ;;
  *) csrutil status | grep -F disabled >/dev/null ;;
esac
