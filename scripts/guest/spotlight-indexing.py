#!/usr/bin/python3
import json
import os
import plistlib
import subprocess
import sys
import time
import uuid


VOLUMES = ("/", "/System/Volumes/Data", "/System/Volumes/Preboot")
DISABLED = ("Indexing disabled.", "Indexing and searching disabled.")
TRANSIENT = ("unknown indexing state", "Index is already changing state")


def volume_info(path):
    info = plistlib.loads(subprocess.check_output(["/usr/sbin/diskutil", "info", "-plist", path], timeout=30))
    if info["MountPoint"] != path or info["FilesystemType"] != "apfs":
        raise ValueError(f"Unexpected mounted volume at {path}")
    return {"mountPoint": path, "device": info["DeviceIdentifier"], "volumeUUID": str(uuid.UUID(info["VolumeUUID"]))}


def indexing_disabled(path, output):
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return len(lines) == 2 and lines[0] == path + ":" and lines[1] in DISABLED


def check_volume(path, disable):
    before = volume_info(path)
    deadline = time.monotonic() + 120
    if disable:
        while True:
            if volume_info(path) != before:
                raise RuntimeError(f"Mounted volume changed at {path}")
            result = subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/mdutil", "-i", "off", path],
                                    capture_output=True, text=True, timeout=30)
            output = result.stdout + result.stderr
            sys.stderr.write(output)
            if result.returncode == 0:
                break
            if time.monotonic() >= deadline or not any(s in output for s in TRANSIENT):
                result.check_returncode()
            time.sleep(5)
    while True:
        result = subprocess.run(["/usr/bin/mdutil", "-s", path], capture_output=True, text=True, timeout=30)
        if result.returncode == 0 and indexing_disabled(path, result.stdout) and not result.stderr.strip():
            break
        output = (result.stdout + result.stderr).strip()
        if time.monotonic() >= deadline or not any(s in output for s in TRANSIENT):
            raise RuntimeError(f"mdutil -s {path} exited {result.returncode}: {output}")
        time.sleep(5)
    if volume_info(path) != before:
        raise RuntimeError(f"Mounted volume changed at {path}")
    return {**before, "status": result.stdout.strip().splitlines()[-1].strip()}


def main():
    mode = os.environ.get("SPOTLIGHT_MODE", "verify")
    if mode == "skip":
        return
    build = subprocess.check_output(["/usr/bin/sw_vers", "-buildVersion"], text=True).strip()
    if mode not in ("disable", "verify") or build not in ("25G72", "25G76", "26C62", "26C91", "26D5036g") or build != os.environ["EXPECTED_BUILD"]:
        raise ValueError("Unexpected Spotlight operation or macOS build")
    session = subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True).strip()
    volumes = [check_volume(path, mode == "disable") for path in VOLUMES]
    receipt = {"build": build, "bootSession": str(uuid.UUID(session)).upper(), "operation": mode, "volumes": volumes}
    print(("SPOTLIGHT_RECEIPT=" if mode == "disable" else "") + json.dumps(receipt, separators=(",", ":")))


if __name__ == "__main__":
    main()
