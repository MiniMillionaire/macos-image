#!/usr/bin/env python3
import contextlib
import datetime
import hashlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci/acceptance"))
spec = importlib.util.spec_from_file_location("construction", ROOT / "ci/acceptance/stock-construction.py")
construction = importlib.util.module_from_spec(spec)
spec.loader.exec_module(construction)
require = construction.require
read = construction.read
FILES = ("disk.img", "nvram.bin", "config.json")


def run(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def capture(*args, **kwargs):
    return run(*args, stdout=subprocess.PIPE, **kwargs).stdout


def snapshot(directory):
    require(all((directory / name).is_file() and not (directory / name).is_symlink() for name in FILES),
            "Invalid parent image")
    return capture("stat", "-f", "%i %z %b %.9Fm %.9Fc", *[directory / name for name in FILES])


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


@contextlib.contextmanager
def software_volume(disk, target):
    attached = plistlib.loads(capture("hdiutil", "attach", "-readonly", "-nomount", "-plist",
                                    "-imagekey", "diskimage-class=CRawDiskImage", disk, timeout=120))
    whole = [e["dev-entry"] for e in attached["system-entities"]
             if e.get("content-hint") == "GUID_partition_scheme" and
             re.fullmatch(r"/dev/disk[0-9]+", e.get("dev-entry", ""))]
    require(len(whole) == 1, "Expected one attached software disk")
    try:
        containers = plistlib.loads(capture("diskutil", "apfs", "list", "-plist"))["Containers"]
        matches = [c for c in containers if [s["DeviceIdentifier"] for s in c["PhysicalStores"]] ==
                   [whole[0].removeprefix("/dev/") + "s2"]]
        require(len(matches) == 1, "Ambiguous software APFS container")
        mounts = {}
        for role in ("System", "Data"):
            volumes = [v for v in matches[0]["Volumes"] if v.get("Roles") == [role]]
            require(len(volumes) == 1, "Ambiguous software " + role + " volume")
            device = volumes[0]["DeviceIdentifier"]
            run("diskutil", "mount", "readOnly", device, stdout=subprocess.DEVNULL)
            info = plistlib.loads(capture("diskutil", "info", "-plist", device))
            require(info["WritableMedia"] is False and info["WritableVolume"] is False and
                    info["VolumeUUID"] == volumes[0]["APFSVolumeUUID"], "Software source is not read-only")
            mounts[role] = Path(info["MountPoint"])
        version = plistlib.loads((mounts["System"] / "System/Library/CoreServices/SystemVersion.plist").read_bytes())
        require({"version": version["ProductVersion"], "build": version["ProductBuildVersion"]} == target,
                "Unexpected mounted software source version")
        yield mounts["Data"], info["APFSVolumeGroupID"]
    finally:
        run("hdiutil", "detach", whole[0], stdout=subprocess.DEVNULL, timeout=60)


def main(profile_path, work, cache):
    profile = read(profile_path)
    target = profile["target"]
    require(target == {"version": "26.7.5", "build": "25G450"} and
            profile["baseConstruction"] == "accepted-software-layer", "Unsupported Base software profile")
    source_profile = read(profile_path.parent.parent / profile["updateBaseProfile"] / "profile.json")
    references = {"system": profile["nativeVanilla"],
                  "software": construction.upgrade_parent_reference(profile_path.parent, profile, source_profile)}
    evidence = Path(os.environ["RUNNER_TEMP"]) / "offline-evidence/base"
    evidence.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, TART_HOME=str(work / "tart"), TART_NO_AUTO_PRUNE="1",
                       PACKER_CONFIG=str(ROOT / "config/packer.json"), GUEST_USERNAME="admin", GUEST_PASSWORD="admin",
                       IMAGE_PROFILE="26.7.5", NATIVE_UPDATE_PRESERVE_TOOLS="true",
                       SSH_ASKPASS=str(ROOT / "ci/acceptance/helpers/askpass.sh"), SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
    parents, before = {}, {}
    for kind, reference in references.items():
        expected = target if kind == "system" else source_profile["target"]
        configuration = json.loads(capture("oras", "manifest", "fetch-config", reference))
        labels = configuration["config"]["Labels"]
        require(configuration["architecture"] == "arm64" and configuration["os"] == "darwin" and
                all(labels.get("dev.macos-image." + key) == value for key, value in {
                    **expected, "variant": "vanilla" if kind == "system" else "base"}.items()), "Wrong parent labels")
        if kind == "software":
            require(labels.get("dev.macos-image.base-security-profile") == construction.PROFILE,
                    "Software parent lacks stock protections")
        save(evidence / (kind + "-parent-configuration.json"), configuration)
        parent_work = work / (kind + "-parent")
        parent_work.mkdir()
        parent_evidence = evidence / (kind + "-parent")
        parent_evidence.mkdir()
        parent = capture("/bin/bash", ROOT / "ci/native-parent.sh", reference, cache, parent_work,
                         parent_evidence, env=environment).decode().strip()
        parents[kind] = Path(parent) / "vm"
        before[kind] = snapshot(parents[kind])
        (evidence / (kind + "-parent-before.txt")).write_bytes(before[kind])
    candidate = work / "tart/vms/candidate"
    candidate.mkdir(parents=True)
    for name in FILES:
        run("/bin/cp", "-c", parents["system"] / name, candidate / name)
        require((parents["system"] / name).stat().st_ino != (candidate / name).stat().st_ino,
                "Candidate overlaps its parent")
    vm = None

    def stage(name, args, timeout=1800, input_data=None):
        with (evidence / (name + ".log")).open("xb") as log:
            run(*args, cwd=ROOT, env=environment, input=input_data, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)

    def stopped():
        state = json.loads(capture("tart", "get", "candidate", "--format", "json", env=environment))
        return state["State"] == "stopped" and state["Running"] is False

    try:
        run("tart", "set", "candidate", "--random-mac", "--cpu", "4", "--memory", "8192",
            "--disk-size", "120", "--relocate-recovery", env=environment)
        known = capture(sys.executable, ROOT / "ci/construction/bottle-layer/guest-public-key.py",
                        candidate / "disk.img", timeout=180)
        (evidence / "known_hosts").write_bytes(known)
        with (evidence / "software-vm.log").open("xb") as log:
            vm = subprocess.Popen(["tart", "run", "candidate", "--no-graphics", "--no-audio", "--no-clipboard"],
                                  env=environment, stdout=log, stderr=subprocess.STDOUT)
        ip = capture("tart", "ip", "candidate", "--wait", "180", env=environment, timeout=190).decode().strip()
        address = ipaddress.ip_address(ip)
        require(address.is_private and not address.is_loopback and not address.is_link_local, "Unexpected guest IP")
        options = ["-F", "/dev/null", "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlias=miso-bootstrap-fixture",
                   "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UserKnownHostsFile=" + str(evidence / "known_hosts"),
                   "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
                   "-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password",
                   "-o", "NumberOfPasswordPrompts=1"]
        remote = ["ssh", *options, "admin@" + ip]
        for _ in range(60):
            require(vm.poll() is None, "Guest stopped before SSH readiness")
            ready = subprocess.run(remote + ["true"], env=environment, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            if ready.returncode == 0:
                break
            time.sleep(1)
        else:
            raise ValueError("Guest SSH did not become ready")
        stage("verify-system", remote + ['test "$(sw_vers -productVersion)" = 26.7.5 && '
              'test "$(sw_vers -buildVersion)" = 25G450 && test ! -e /opt/homebrew'])
        grow = (ROOT / "scripts/guest/grow-filesystem.sh").read_bytes()
        for action in ("grow", "verify"):
            stage("filesystem-" + action, remote + ["env TARGET_DISK_SIZE_GB=120 APFS_RESIZE_ACTION=" + action +
                  " /bin/bash -s"], input_data=grow)
        paths = read(ROOT / "config/miso/base-software-paths.json")
        with software_volume(parents["software"] / "disk.img", source_profile["target"]) as (data, identity):
            require(all((data / path).exists() or (data / path).is_symlink() for path in paths), "Missing Base software")
            require({p.name for p in (data / "Users/admin/.ssh").iterdir()} == {"known_hosts"} and
                    {p.name for p in (data / "Users/admin/.homebrew").iterdir()} <= {"trust.json", "trust.json.lock"},
                    "Unexpected private source files")
            revision = capture("git", "-C", data / "opt/homebrew", "rev-parse", "HEAD").decode().strip()
            require(revision == profile["homebrewCommit"], "Unexpected software Homebrew revision")
            with (evidence / "software-archive.log").open("xb") as archive_log, \
                 (evidence / "software-extraction.log").open("xb") as extraction_log:
                archive = subprocess.Popen(["/usr/bin/tar", "--acls", "--xattrs", "-cf", "-", "-C", str(data), *paths],
                                           stdout=subprocess.PIPE, stderr=archive_log)
                extract = None
                try:
                    extract = subprocess.Popen(remote + ["sudo -n /usr/bin/tar --acls --xattrs -xpf - -C /"],
                                               env=environment, stdin=archive.stdout,
                                               stdout=extraction_log, stderr=subprocess.STDOUT)
                    archive.stdout.close()
                    extraction_exit = extract.wait(timeout=3600)
                    archive_exit = archive.wait(timeout=30)
                    require(extraction_exit == archive_exit == 0, "Base software transfer failed")
                finally:
                    for process in (archive, extract):
                        if process is not None and process.poll() is None:
                            process.terminate()
                            process.wait(timeout=30)
            save(evidence / "software-installation.json", dict(method="accepted-base-software", transfer="native-tar-over-ssh",
                 target=target, sourceTarget=source_profile["target"], sourceReadOnly=True, paths=paths,
                 homebrewRevision=revision, sourceVolumeGroup=identity, archiveExit=archive_exit,
                 extractionExit=extraction_exit, completedAt=datetime.datetime.now(datetime.timezone.utc).isoformat()))
        for source, name in ((evidence / "software-installation.json", "base-software-installation.json"),
                             (ROOT / "scripts/guest/enable-automation-mode.expect", "enable-automation-mode.expect")):
            run("scp", *options, source, "admin@" + ip + ":/private/tmp/" + name, env=environment, timeout=60)
        stage("configure-software", remote + ["/bin/bash -s"],
              input_data=(ROOT / "scripts/guest/configure-base-software.sh").read_bytes())
        (evidence / "software-configuration.json").write_bytes(capture(*remote,
            "cat /private/tmp/base-software-configured.json", env=environment, timeout=30))
        stage("remove-staging", remote + ["rm /private/tmp/base-software-installation.json "
              "/private/tmp/base-software-configured.json /private/tmp/enable-automation-mode.expect"])
        shutdown = subprocess.run(remote + ["sudo -n /sbin/shutdown -h now"], env=environment,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=60)
        require(shutdown.returncode in (0, 255), "Guest shutdown failed")
        vm.wait(timeout=180)
        require(stopped(), "Configured Base is still running")
        (work / "bin").mkdir(exist_ok=True)
        run("go", "build", "-trimpath", "-o", work / "bin/setup-assistant", "./cmd/setup-assistant", cwd=ROOT)
        stage("native-finalization", ["/bin/bash", ROOT / "ci/native-finalize.sh", "26.7.5", candidate,
                                      evidence / "native-finalization.json"])
        stage("prepare-desktop", ["/bin/bash", ROOT / "ci/construction/prepare-upgraded.sh", work,
                                  evidence / "desktop", "base"], timeout=2400)
        stage("desktop-cleanup", ["packer", "build", "-color=false", "-var", "vm_name=candidate",
              "-var", "guest_username=admin", "-var", "guest_password=admin", "templates/clean-desktop.pkr.hcl"])
        output = work / "images/base"
        output.mkdir(parents=True)
        for name in FILES:
            run("/bin/cp", "-c", candidate / name, output / name)
        stage("shrink", ["/bin/bash", ROOT / "ci/shrink-isolated-image.sh", "26.7.5", output,
                         evidence / "disk-shrink.json"], timeout=2400)
        (evidence / "native-certificate-trust.json").write_bytes((evidence / "desktop/trust.json").read_bytes())
        require(stopped(), "Final candidate is still running")
        for kind, parent in parents.items():
            require(snapshot(parent) == before[kind], "Parent image changed")
        receipt = dict(schemaVersion=1, target=target, variant="base", stage="native-software-layer",
                       method="accepted-software-layer", vmStarted=True, finalStopped=True,
                       parentReference=references["system"], softwareParentReference=references["software"],
                       parentUnchanged=True, softwareParentUnchanged=True, preservedBaseTools=True,
                       baseSecurityProfile=construction.PROFILE, softwareParentTarget=source_profile["target"])
        for key, name in (("systemParentConfiguration", "system-parent-configuration"),
                          ("softwareParentConfiguration", "software-parent-configuration"),
                          ("softwareInstallation", "software-installation"), ("softwareConfiguration", "software-configuration"),
                          ("certificateTrust", "native-certificate-trust")):
            receipt[key + "SHA256"] = hashlib.sha256((evidence / (name + ".json")).read_bytes()).hexdigest()
        construction.validate_software_base(evidence, profile_path.parent, profile,
                                            {"constructionSHA256": "0" * 64}, receipt)
        save(evidence / "construction.json", receipt)
    finally:
        if not stopped():
            run("tart", "stop", "candidate", "--timeout", "30", env=environment, timeout=60)
        if vm is not None:
            vm.wait(timeout=60)
        for kind, parent in parents.items():
            after = snapshot(parent)
            (evidence / (kind + "-parent-after.txt")).write_bytes(after)
            require(after == before[kind], "Parent image changed")


if __name__ == "__main__":
    def interrupted(signum, _frame):
        raise InterruptedError("Construction interrupted by signal " + str(signum))

    signal.signal(signal.SIGTERM, interrupted)
    main(*[Path(arg).resolve(strict=True) for arg in sys.argv[1:]])
