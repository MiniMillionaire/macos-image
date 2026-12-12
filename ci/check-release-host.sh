#!/bin/bash
set -euo pipefail

if ! /usr/bin/perl -e 'alarm 30; exec { $ARGV[0] } @ARGV or die "exec: $!"' \
    "$@" hdiutil info -plist </dev/null | plutil -lint -s -- -; then
  echo '::error::The release runner could not inspect disk images noninteractively. Check its configured build privileges before retrying.' >&2
  exit 1
fi
