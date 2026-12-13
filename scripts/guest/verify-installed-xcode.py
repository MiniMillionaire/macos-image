#!/Library/Developer/CommandLineTools/usr/bin/python3
import json
import os
import stat
import subprocess
from pathlib import Path


def compression_usage(application):
    seen = set()
    files = compressed = logical = allocated = 0
    for directory, _, names in os.walk(application):
        for name in names:
            item = (Path(directory) / name).lstat()
            if not stat.S_ISREG(item.st_mode) or item.st_ino in seen:
                continue
            seen.add(item.st_ino)
            files += 1
            if item.st_flags & stat.UF_COMPRESSED:
                compressed += 1
                logical += item.st_size
                allocated += item.st_blocks * 512
    return dict(files=files, compressedFiles=compressed, compressedLogicalBytes=logical,
                compressedAllocatedBytes=allocated)


def main():
    version = os.environ["XCODE_VERSION"]
    application = Path("/Applications") / f"Xcode_{version}.app"
    developer = application / "Contents/Developer"
    selected = subprocess.check_output(["/usr/bin/xcode-select", "-p"], text=True).strip()
    if Path(selected) != developer:
        raise SystemExit(f"Unexpected developer directory: {selected}")
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", "--ignore-resources",
                    application], check=True, timeout=180)
    usage = compression_usage(application)
    print(json.dumps(usage, sort_keys=True), flush=True)
    if not usage["compressedFiles"] or usage["compressedAllocatedBytes"] >= usage["compressedLogicalBytes"]:
        raise SystemExit("Expected filesystem compression from the installed Xcode archive")
    output = subprocess.check_output([developer / "usr/bin/xcodebuild", "-version"], text=True, timeout=120)
    if output.splitlines()[:1] != [f"Xcode {version}"]:
        raise SystemExit(f"Unexpected Xcode version: {output}")


if __name__ == "__main__":
    main()
