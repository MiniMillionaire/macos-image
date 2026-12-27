#!/bin/bash
set -euo pipefail
[[ $# == 1 ]] || exit 2
directory=$(cd "$(dirname "$0")" && pwd -P)
command=(/usr/bin/python3 "$directory/stock-privacy.py" "$1")
if [[ $EUID == 0 ]]; then
  exec "${command[@]}"
elif [[ -n ${MISO_ROOT_COMMAND:-} ]]; then
  exec "$MISO_ROOT_COMMAND" "${command[@]}"
elif [[ -n ${MISO_PRIVACY_HELPER_PROFILE:-} ]]; then
  exec /bin/bash "$directory/inspect-privacy-isolated.sh" "$MISO_PRIVACY_HELPER_PROFILE" "$1"
else
  exec sudo -n "${command[@]}"
fi
