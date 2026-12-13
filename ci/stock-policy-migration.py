#!/usr/bin/env python3
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "construction/bottle-layer"))
from factory_vm import attached_data, clone_probe, command, readonly_data
from software_common import require

SCREEN_RECORDING_POLICY = "ScreenCapture"

TARGETS = {
    "26.6": ("25G72", "04fbb9e0-6907-4573-8294-e3ba0f720708", "5ca073b25383c40bad6fa32c8e6f3f62b073e2449a33a9be183e230bc13eedcb"),
    "26.6.1": ("25G76", "6e4b5938-8394-45dc-a2c8-5bdda5dc7f59", "cda89461b11890faee3977da823b169b58a92eba1dd5fd1e74c26a2c2285f8bc"),
}
POLICY = Path("Library/Application Support/com.apple.TCC/SiteOverrides.plist")
AGENT = {"Allowed": True, "Identifier": "com.apple.screensharing.agent", "IdentifierType": "bundleID",
         "CodeRequirement": 'identifier "com.apple.screensharing.agent" and anchor apple'}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_plist(*args):
    return plistlib.loads(command(*args, stdout=subprocess.PIPE, timeout=90).stdout)


def policy_file(volume):
    path = volume / POLICY
    require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_size <= 4096,
            "Invalid inherited project policy file")
    return path


def revised(raw, pin):
    require(sha(raw) == pin and plistlib.loads(raw) == {"Services": {SCREEN_RECORDING_POLICY: [AGENT], "PostEvent": [AGENT]}},
            "Inherited policy differs from the known project-generated policy")
    policy = plistlib.loads(raw)
    del policy["Services"][SCREEN_RECORDING_POLICY]
    fmt = plistlib.FMT_BINARY if raw.startswith(b"bplist00") else plistlib.FMT_XML
    return plistlib.dumps(policy, fmt=fmt, sort_keys=False)


def apply(version, share):
    build, identity, pin = TARGETS[version]
    require(os.geteuid() == 0 and share == Path("/Volumes/My Shared Files/control") and
            subprocess.check_output(["/usr/bin/sw_vers", "-buildVersion"], text=True).strip() == "25G72",
            "This operation requires the enrolled isolated builder")
    disk = share / "image/disk.img"
    require(disk.is_file() and not disk.is_symlink(), "Missing dedicated image copy")
    entities = read_plist("/usr/bin/hdiutil", "attach", "-readwrite", "-nobrowse", "-owners", "on",
                          "-imagekey", "diskimage-class=CRawDiskImage", "-plist", disk)["system-entities"]
    whole, = [entry["dev-entry"] for entry in entities if entry.get("content-hint") == "GUID_partition_scheme"
              and re.fullmatch("/dev/disk[0-9]+", entry.get("dev-entry", ""))]
    try:
        containers = read_plist("/usr/sbin/diskutil", "apfs", "list", "-plist")["Containers"]
        device, mount, observed = attached_data(entities, whole, containers)
        info = read_plist("/usr/sbin/diskutil", "info", "-plist", device)
        require(observed == identity and info["DeviceNode"] == device and info["MountPoint"] == str(mount) and
                info["FilesystemType"] == "apfs" and info["WritableVolume"] and info["GlobalPermissionsEnabled"],
                "Wrong staging Data volume")
        path = policy_file(mount)
        with os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW), "r+b") as file:
            state = os.fstat(file.fileno())
            require(stat.S_ISREG(state.st_mode) and state.st_nlink == 1 and state.st_uid == state.st_gid == 0,
                    "Unexpected project policy metadata")
            old = file.read(4097)
            new = revised(old, pin)
            file.seek(0)
            file.write(new)
            file.truncate()
            file.flush()
            os.fsync(file.fileno())
    finally:
        command("/usr/bin/hdiutil", "detach", whole, timeout=60)
    with readonly_data(disk, identity) as (volume, _):
        require(policy_file(volume).read_bytes() == new, "Detached guest readback differs")
    result = {"schemaVersion": 1, "target": {"version": version, "build": build}, "dataVolumeUUID": identity,
              "beforeSHA256": sha(old), "afterSHA256": sha(new), "projectScreenRecordingGrantRemoved": True,
              "otherPolicyPreserved": True, "readonlyVerified": True}
    (share / "restore-stock-policy.json").write_text(json.dumps(result) + "\n")


def file_state(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, "Expected an independent staging disk")
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


def check_stopped(disk):
    result = subprocess.run(["/usr/sbin/lsof", "-t", disk], capture_output=True, timeout=30)
    require(result.returncode == 1 and not result.stdout and
            all(Path(image["image-path"]).resolve() != disk for image in read_plist("/usr/bin/hdiutil", "info", "-plist")["images"]),
            "The staging disk is in use")


def migrate(version, source, evidence):
    build, identity, pin = TARGETS[version]
    require(os.geteuid() != 0 and source.resolve(strict=True) == source and source.parts[-3:] == ("tart", "vms", "base") and
            source.parent.parent.parent.parent.name == "final-base", "Expected the finalizer's dedicated staging image")
    disk = source / "disk.img"
    initial = file_state(disk)
    check_stopped(disk)
    require(evidence.is_absolute() and evidence.resolve() == evidence, "Invalid policy evidence directory")
    evidence.mkdir(mode=0o700, exist_ok=True)
    receipt = evidence / "screen-policy-migration.json"
    pending = evidence / "migration-pending.json"
    with readonly_data(disk) as (volume, actual_uuid):
        candidate = volume / POLICY
        try:
            candidate.lstat()
        except FileNotFoundError:
            raw = None
        else:
            raw = policy_file(volume).read_bytes()
        if receipt.exists() or pending.exists():
            rec = json.loads((receipt if receipt.exists() else pending).read_bytes())
            current = sha(raw) if raw is not None else None
            if (rec["afterSHA256"] == current and rec["dataVolumeUUID"] == actual_uuid and
                    rec["target"] == {"version": version, "build": build} and rec["readonlyVerified"] is True):
                if not receipt.exists():
                    os.replace(pending, receipt)
                return
            require(not receipt.exists() and current == pin, "Migration receipt belongs to another disk")
        if raw is None or sha(raw) != pin:
            spec = importlib.util.spec_from_file_location("stock_privacy", ROOT / "acceptance/stock-privacy.py")
            verifier = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(verifier)
            verifier.audit(volume)
            current = sha(raw) if raw is not None else None
            result = {"schemaVersion": 1, "target": {"version": version, "build": build}, "dataVolumeUUID": actual_uuid,
                      "beforeSHA256": current, "afterSHA256": current, "projectScreenRecordingGrantRemoved": False,
                      "priorProjectGrantAbsent": True, "otherPolicyPreserved": True, "readonlyVerified": True}
            pending.write_text(json.dumps(result) + "\n")
            os.replace(pending, receipt)
            return
        require(actual_uuid == identity, "Legacy override found on a different, unregistered source")
        new = revised(raw, pin)
    job = Path(tempfile.mkdtemp(prefix=".stock-policy-", dir=source.parent))
    try:
        image = job / "share/image"
        image.mkdir(parents=True)
        clone = image / "disk.img"
        clone_probe(disk, clone)
        code = job / "inputs/ci"
        code.mkdir(parents=True)
        for name in ("checkpoint-builder.sh","restore-stock-policy.sh","stock-policy-migration.py"):
            shutil.copyfile(ROOT / name, code / name)
        library = Path("construction/bottle-layer")
        (code/library).mkdir(parents=True)
        for name in ("factory_vm.py","software_volume.py","software_common.py"):
            shutil.copyfile(ROOT/library/name, code/library/name)
        fixture = Path(os.environ.get("MISO_BOOTSTRAP_FIXTURE", Path.home()/".local/share/macos-image/ci-fixtures/25G72"))
        command("/bin/bash", code/"checkpoint-builder.sh", version, job, fixture, code.parent, "restore-stock-policy")
        result = json.loads((job/"share/restore-stock-policy.json").read_bytes())
        require(result == {"schemaVersion":1,"target":{"version":version,"build":build},"dataVolumeUUID":identity,
                "beforeSHA256":pin,"afterSHA256":sha(new),"projectScreenRecordingGrantRemoved":True,
                "otherPolicyPreserved":True,"readonlyVerified":True}, "Invalid isolated migration receipt")
        with readonly_data(clone, identity) as (volume, _):
            require(policy_file(volume).read_bytes() == new, "Independent detached policy readback failed")
        require(file_state(disk) == initial, "Staging disk changed during migration")
        check_stopped(disk)
        pending.write_text(json.dumps(result) + "\n")
        os.replace(clone, disk)
        os.replace(pending, receipt)
    finally:
        if (job/"build.log").is_file():
            shutil.copyfile(job/"build.log", evidence/"migration-builder.log")
        shutil.rmtree(job)


if __name__ == "__main__":
    operation, version, *args = sys.argv[1:]
    if operation == "apply" and len(args) == 1:
        apply(version, Path(args[0]))
    elif operation == "migrate" and len(args) == 2:
        migrate(version, *map(Path, args))
    else:
        raise SystemExit("Unexpected policy operation")
