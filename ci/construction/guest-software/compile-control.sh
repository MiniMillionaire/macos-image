#!/bin/sh
set -eu
work=$(/usr/bin/mktemp -d /private/tmp/miso-compile.XXXXXX)
tools=/Library/Developer/CommandLineTools/usr/bin
trap '/bin/rm -f "$work/main.c" "$work/main.o" "$work/ar.a" "$work/libtool.a" "$work/program"; /bin/rmdir "$work"' EXIT
printf '#include <stdio.h>\nint main(void){puts("offline-target");return 0;}\n' > "$work/main.c"
"$tools/clang" -target "arm64-apple-macos$MACOSX_DEPLOYMENT_TARGET" -c "$work/main.c" -o "$work/main.o"
for _ in 1 2 3 4 5 6 7 8 9 10; do
  "$tools/ar" crs "$work/ar.a" "$work/main.o"
  "$tools/libtool" -static -o "$work/libtool.a" "$work/main.o"
  "$tools/ranlib" "$work/libtool.a"
done
"$tools/clang" -target "arm64-apple-macos$MACOSX_DEPLOYMENT_TARGET" "$work/ar.a" -o "$work/program"
"$work/program" > /dev/null
"$tools/clang" -target "arm64-apple-macos$MACOSX_DEPLOYMENT_TARGET" "$work/libtool.a" -o "$work/program"
"$work/program"
