#!/usr/bin/env python3
import os
from pathlib import Path
import plistlib
import subprocess
from uuid import UUID


def disk_info(*args):
    return plistlib.loads(subprocess.check_output(["/usr/sbin/diskutil", *args]))


def has_boot_assets(root, group):
    for boot in (root / group / "boot").glob("*"):
        if all((boot / name).is_file() for name in (
            "System/Library/Caches/apticket.der",
            "System/Library/Caches/com.apple.kernelcaches/kernelcache",
            "usr/standalone/firmware/arm64eBaseSystem.dmg",
        )):
            return True
    return False


def main():
    if os.geteuid() != 0:
        raise RuntimeError("Root access is required to inspect the guest Recovery volume")
    system = disk_info("info", "-plist", "/")
    group = str(UUID(system["APFSVolumeGroupID"])).upper()
    container, = disk_info("apfs", "list", "-plist", system["APFSContainerReference"])["Containers"]
    recovery, = [v for v in container["Volumes"] if v["Roles"] == ["Recovery"]]
    device = recovery["DeviceIdentifier"]
    mount = recovery.get("MountPoint")
    if not mount:
        subprocess.run(["/usr/sbin/diskutil", "mount", "readOnly", "nobrowse", device], check=True)
        info = disk_info("info", "-plist", device)
        if info["WritableVolume"]:
            raise RuntimeError("The guest Recovery inspection mount must be read-only")
        mount = info["MountPoint"]
    ready = has_boot_assets(Path(mount), group)
    print("PAIRED_RECOVERY=" + ("ready" if ready else "incomplete"))


if __name__ == "__main__":
    main()
