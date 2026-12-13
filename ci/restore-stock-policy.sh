#!/bin/bash
set -euo pipefail
[[ $(id -u) == 0 && "$2" == '/Volumes/My Shared Files/control' ]]
exec /usr/bin/python3 "$(dirname "$0")/stock-policy-migration.py" apply "$1" "$2"
