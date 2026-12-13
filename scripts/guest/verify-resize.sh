#!/usr/bin/env bash
set -euo pipefail
export APFS_RESIZE_ACTION=verify
exec /bin/bash "$(dirname "$0")/grow-filesystem.sh"
