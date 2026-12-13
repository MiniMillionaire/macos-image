import contextlib
import ctypes
import ipaddress
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from software_common import regular_input, require
from software_volume import Volume, ownership_enabled


def command(*args, **options):
    return subprocess.run([str(arg) for arg in args], check=True, **options)


def stop(tart, env, name, process):
    if process.poll() is None:
        command(tart, "stop", name, "--timeout", "30", env=env, timeout=60)
    process.wait(timeout=60)
    state = json.loads(command(tart, "get", name, "--format", "json", env=env, stdout=subprocess.PIPE).stdout)
    require(state["State"] == "stopped" and state["Running"] is False, "Private VM is still running")
    return state


def clone_probe(disk, destination):
    require(disk.stat().st_dev == destination.parent.stat().st_dev, "Public-key probe must share the guest disk volume")
    clonefile = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True).clonefile
    clonefile.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int)
    clonefile.restype = ctypes.c_int
    if clonefile(os.fsencode(disk), os.fsencode(destination), 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), destination)


def host_pin(disk, helper, directory, process):
    key = directory / "known_hosts"
    for _ in range(36):
        require(process.poll() is None, "Guest exited before SSH became available")
        clone = directory / "host-key-probe.img"
        clone_probe(disk, clone)
        try:
            require(not os.path.samefile(disk, clone), "Public-key probe overlaps running disk")
            result = subprocess.run([sys.executable, str(helper), str(clone)], stdout=subprocess.PIPE)
            if result.returncode == 0:
                fields = result.stdout.decode().strip().split()
                require(len(fields) == 3 and re.fullmatch(r"[a-zA-Z0-9-]+", fields[0]) and
                        fields[1] == "ssh-ed25519" and re.fullmatch(r"[A-Za-z0-9+/=]+", fields[2]), "Invalid public SSH identity")
                key.write_bytes(result.stdout)
                return fields[0], key
            require(result.returncode == 75, "Could not read the private guest's public key")
        finally:
            clone.unlink(missing_ok=True)
        time.sleep(2)
    raise ValueError("Guest did not persist an SSH host key")


def boot_stage(tart, env, vm, disk, pin_helper, shared, evidence, mode, *, self_shutdown=False, files=None):
    evidence.mkdir()
    guest_output = Path(tempfile.mkdtemp(prefix="guest-output-", dir=evidence.parent))
    with (evidence / "boot.log").open("xb") as log:
        process = subprocess.Popen([str(tart), "run", vm, "--no-graphics", "--no-audio", "--no-clipboard",
                                    "--dir", "bottle-inputs:" + str(shared) + ":ro",
                                    "--dir", "bottle-evidence:" + str(guest_output)], env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            ip = command(tart, "ip", vm, "--wait", "180", env=env, timeout=190,
                         stdout=subprocess.PIPE).stdout.decode().strip()
            address = ipaddress.ip_address(ip)
            require(address.is_private and not address.is_loopback and not address.is_link_local, "Unexpected VM network")
            for _ in range(45):
                require(process.poll() is None, "Guest exited before the SSH key exchange")
                scan = subprocess.run(["/usr/bin/ssh-keyscan", "-T", "3", "-t", "ed25519", ip],
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                keys = {tuple(line.split()[1:]) for line in scan.stdout.splitlines() if len(line.split()) == 3 and line.split()[1] == b"ssh-ed25519"}
                if keys:
                    break
                time.sleep(2)
            else:
                raise ValueError("Guest SSH key exchange did not become available")
            with tempfile.TemporaryDirectory(prefix="pin-", dir=env["TART_HOME"]) as temporary:
                alias, known = host_pin(disk, pin_helper, Path(temporary), process)
                require(keys == {tuple(known.read_bytes().split()[1:])}, "Guest public key differs from its APFS clone")
                askpass = Path(__file__).resolve().parents[2] / "acceptance/helpers/askpass.sh"
                ssh_env = dict(os.environ, SSH_ASKPASS=str(askpass), SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
                ssh = ["/usr/bin/ssh", "-T", "-F", "/dev/null", "-o", "StrictHostKeyChecking=yes",
                       "-o", "IdentitiesOnly=yes", "-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password",
                       "-o", "NumberOfPasswordPrompts=1", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
                       "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={known}", "-o", f"HostKeyAlias={alias}",
                       "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "admin@" + ip]
                for _ in range(20):
                    result = subprocess.run(ssh + ["true"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=ssh_env)
                    if result.returncode == 0:
                        break
                    require(process.poll() is None, "Guest exited during SSH setup")
                    time.sleep(2)
                else:
                    raise ValueError("Pinned SSH login unavailable")
                remote = "/bin/bash '/Volumes/My Shared Files/bottle-inputs/guest-stage.sh' " + mode
                if self_shutdown:
                    remote = ("nohup " + remote + " </dev/null >'/Volumes/My Shared Files/bottle-evidence/guest.log' 2>&1 &")
                with (evidence / "guest.log").open("xb") as guest_log:
                    command(*ssh, remote, env=ssh_env, stdin=subprocess.DEVNULL, stdout=guest_log, stderr=subprocess.STDOUT, timeout=3600)
                if self_shutdown:
                    process.wait(timeout=5400)
                    with regular_input(guest_output / "exit") as stream:
                        require(stream.read(8) == b"0\n", "Offline application worker failed")
                else:
                    shutdown = subprocess.run(ssh + ["/usr/bin/sudo -n /sbin/shutdown -h now"], env=ssh_env, stdin=subprocess.DEVNULL,
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
                    require(shutdown.returncode in (0, 255), "Guest shutdown failed")
                    process.wait(timeout=180)
        finally:
            state = stop(tart, env, vm, process)
            (evidence / "stopped.json").write_text(json.dumps(state) + "\n")

    if files is None:
        files = ["verify-runtime.json", "runtime-journal.json", "postinstall.json", "data.plist", "boot-session"]
        if mode == "factory":
            files += ["install-guest.json", "install-journal.json"]
    for name in files:
        with regular_input(guest_output / name) as stream:
            size = os.fstat(stream.fileno()).st_size
            require(0 < size <= 32 * 1024**2, "Unexpected guest evidence size")
            with (evidence / name).open("xb") as dest:
                shutil.copyfileobj(stream, dest)
    shutil.rmtree(guest_output)


def attached_data(entities, whole, containers):
    members = {e["dev-entry"]:e for e in entities if e.get("dev-entry")}
    require(len(members) == sum(bool(e.get("dev-entry")) for e in entities), "Duplicate attached device")
    stores = [node.removeprefix("/dev/") for node, value in members.items()
              if re.fullmatch(re.escape(whole) + r"s[0-9]+", node) and
              value.get("content-hint", "").upper() in {"APPLE_APFS", "7C3457EF-0000-11AA-AA11-00306543ECAC"}]
    require(len(stores) == 1, "Expected one main APFS physical store on the attached disk")
    matches = [c for c in containers if [s["DeviceIdentifier"] for s in c["PhysicalStores"]] == stores]
    require(len(matches) == 1 and "/dev/" + matches[0]["ContainerReference"] in members,
            "Expected one APFS container on the attached physical store")
    data = [v for v in matches[0]["Volumes"] if v.get("Roles") == ["Data"]]
    require(len(data) == 1, "Expected one APFS Data volume")
    device = "/dev/" + data[0]["DeviceIdentifier"]
    mount = members.get(device, {}).get("mount-point")
    require(mount and Path(mount).is_absolute(), "Attached Data volume is not mounted")
    return device, Path(mount), str(uuid.UUID(data[0]["APFSVolumeUUID"]))


@contextlib.contextmanager
def readonly_data(image, expected_uuid=None):
    attached = plistlib.loads(command("/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-owners", "on",
                                      "-imagekey", "diskimage-class=CRawDiskImage", "-plist", image,
                                      stdout=subprocess.PIPE, timeout=120).stdout)
    entities = attached["system-entities"]
    whole = [e["dev-entry"] for e in entities if e.get("content-hint") == "GUID_partition_scheme" and
             re.fullmatch(r"/dev/disk[0-9]+", e.get("dev-entry", ""))]
    require(len(whole) == 1, "Expected one attached GUID disk")
    try:
        containers = plistlib.loads(command("/usr/sbin/diskutil", "apfs", "list", "-plist",
                                            stdout=subprocess.PIPE, timeout=30).stdout)["Containers"]
        device, mount, identity = attached_data(entities, whole[0], containers)
        info = plistlib.loads(command("/usr/sbin/diskutil", "info", "-plist", device,
                                      stdout=subprocess.PIPE, timeout=30).stdout)
        require(info["DeviceNode"] == device and info["MountPoint"] == str(mount) and
                info["FilesystemType"] == "apfs" and str(uuid.UUID(info["VolumeUUID"])) == identity and
                info["WritableMedia"] is False and info["WritableVolume"] is False and
                info["GlobalPermissionsEnabled"] is True and
                (expected_uuid is None or identity == str(uuid.UUID(expected_uuid))), "Wrong stopped Data volume")
        scope = Volume(mount)
        try:
            require(ownership_enabled(mount), "Detached Data ownership is disabled")
            yield mount, identity
        finally:
            os.close(scope.fd)
    finally:
        command("/usr/bin/hdiutil", "detach", whole[0], stdout=subprocess.DEVNULL, timeout=60)
