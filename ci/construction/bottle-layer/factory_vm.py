import contextlib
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


def output(*args):
    return command(*args, stdout=subprocess.PIPE).stdout


def read_plist(*args):
    return plistlib.loads(output(*args))


def stop(tart, env, name, process):
    if process.poll() is None:
        command(tart, "stop", name, "--timeout", "30", env=env, timeout=60)
    process.wait(timeout=60)
    state = json.loads(command(tart, "get", name, "--format", "json", env=env, stdout=subprocess.PIPE).stdout)
    require(state["State"] == "stopped" and state["Running"] is False, "Private VM is still running")
    return state


def host_pin(disk, helper, directory, process):
    key = directory / "known_hosts"
    for _ in range(36):
        require(process.poll() is None, "Guest exited before SSH became available")
        clone = directory / "host-key-probe.img"
        command("/bin/cp", "-c", disk, clone)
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
            with tempfile.TemporaryDirectory(prefix="pin-", dir=evidence.parent) as temporary:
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


@contextlib.contextmanager
def readonly_data(image, workspace, key_helper, expected_uuid=None):
    mount = Path(tempfile.mkdtemp(prefix="data-", dir=workspace)).resolve()
    attached = read_plist("/usr/bin/hdiutil", "attach", "-readonly", "-nomount", "-owners", "on",
                          "-imagekey", "diskimage-class=CRawDiskImage", "-plist", image)
    devices = [e["dev-entry"] for e in attached["system-entities"] if e.get("content-hint") == "GUID_partition_scheme"
               and re.fullmatch(r"/dev/disk\d+", e.get("dev-entry", ""))]
    require(len(devices) == 1, "Expected one raw disk attachment")
    device = devices[0]
    try:
        volume = key_helper.data_volume(device)
        command("/usr/sbin/diskutil", "mount", "readOnly", "nobrowse", "-mountOptions", "owners",
                "-mountPoint", mount, volume, stdout=subprocess.DEVNULL)
        info = read_plist("/usr/sbin/diskutil", "info", "-plist", volume)
        identity = str(uuid.UUID(info["VolumeUUID"]))
        require(info["WritableMedia"] is False and info["WritableVolume"] is False and
                info["GlobalPermissionsEnabled"] is True and Path(info["MountPoint"]).resolve() == mount and
                (expected_uuid is None or identity == str(uuid.UUID(expected_uuid))), "Wrong stopped Data volume")
        scope = Volume(mount)
        try:
            require(ownership_enabled(scope.path), "Detached Data ownership is disabled")
            yield mount, identity
        finally:
            os.close(scope.fd)
    finally:
        command("/usr/bin/hdiutil", "detach", device, stdout=subprocess.DEVNULL)
        mount.rmdir()
