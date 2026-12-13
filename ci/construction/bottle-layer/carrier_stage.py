import argparse
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import uuid

from package_layer import file_hash
from software_common import json_bytes, regular_input, require


HERE = Path(__file__).resolve().parent
CI = HERE.parents[1]
MISO_SHA = "85e262dd578afe747f78ef306cac729a6cd3eb527cc06afd1bc3e4c3cda7366d"
PIN_SHA = "ecf13d592fabe5c3cabed4efd67299b99b97163da5c9b2765c591707aa0d7164"


def validate_layout(desc):
    require(desc["path"] == "builder/share/workspace.sparseimage" and desc["work"] == "work",
            "Unexpected checkpoint carrier layout")
    return uuid.UUID(desc["volumeUUID"])


class Carrier:
    def __init__(self, job, volume_id):
        self.image = job/"share/workspace.sparseimage"
        self.mount = job/"mount"
        self.uuid = uuid.UUID(volume_id)
        self.attached = False

    def attach(self):
        subprocess.run(["/usr/bin/hdiutil", "attach", "-readwrite", "-nobrowse", "-owners", "off",
                        "-mountpoint", self.mount, self.image], check=True)
        self.attached = True
        info = plistlib.loads(subprocess.check_output(["/usr/sbin/diskutil","info","-plist",self.mount]))
        require(uuid.UUID(info["VolumeUUID"]) == self.uuid and info["FilesystemType"] == "apfs" and
                Path(info["MountPoint"]).resolve() == self.mount and info["WritableVolume"] is True and
                info["GlobalPermissionsEnabled"] is False, "Unexpected private carrier volume or mount options")

    def detach(self):
        if self.attached:
            subprocess.run(["/usr/bin/hdiutil", "detach", self.mount], check=True)
            self.attached = False


def stamp(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode), "Carrier must be a regular file")
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


@contextmanager
def private_carrier(source, job, volume_id):
    original = stamp(source)
    carrier = Carrier(job, volume_id)
    carrier.mount.mkdir()
    subprocess.run(["/bin/cp", "-c", source, carrier.image], check=True)
    require(not source.samefile(carrier.image) and source.stat().st_dev == carrier.image.stat().st_dev,
            "Expected an independent same-volume APFS clone")
    try:
        carrier.attach()
        yield carrier
    finally:
        carrier.detach()
        require(stamp(source) == original, "Producer carrier changed during bottle construction")


def check_parent(work, receipt):
    record = receipt["importedVanilla"]
    manifest = work/"vanilla/manifest.json"
    journal = work/"base/journal.json"
    require(record["path"] == "manifest.json" and record["bytes"] == manifest.stat().st_size and
            record["sha256"] == file_hash(manifest) and file_hash(journal) == receipt["journal"]["sha256"],
            "Accepted parent manifest or bootstrap journal changed")
    with regular_input(manifest) as stream:
        parent = json_bytes(stream.read())
    with regular_input(journal) as stream:
        bootstrap = json_bytes(stream.read())
    require(parent["target"] == receipt["target"] and parent["published_disk"]["reference"] == receipt["parent"]["reference"] and
            bootstrap["result"]["checkpoint"]["vanilla"] == record, "Bootstrap does not belong to the accepted published parent")


def build(source, receipt, job, miso, pin_helper):
    require(os.getuid() != 0 and file_hash(miso) == MISO_SHA and file_hash(pin_helper) == PIN_SHA,
            "Expected the release runner and pinned tools")
    desc = receipt["carrier"]
    validate_layout(desc)
    src = source/desc["path"]
    require(src.resolve(strict=True) == src, "Redirected checkpoint carrier")
    (job/"share").mkdir()
    readonly = job/"readonly"
    (readonly/"ci").mkdir(parents=True)
    for name in ("checkpoint-builder.sh", "guest-bottles.sh"):
        shutil.copyfile(CI/name, readonly/"ci"/name)

    module = importlib.util.spec_from_file_location("bottle_stage", HERE/"run-stage.py")
    stage = importlib.util.module_from_spec(module)
    module.loader.exec_module(stage)
    with private_carrier(src, job, desc["volumeUUID"]) as carrier:
        work = carrier.mount/"work"
        destination = work/"bottle-stage"
        check_parent(work, receipt)
        require(file_hash(work/"bin/miso") == MISO_SHA, "Producer used a different MISO release")
        target = receipt["target"]
        args = argparse.Namespace(bootstrap_journal=work/"base/journal.json", bootstrap_journal_sha256=receipt["journal"]["sha256"],
                                  recipe=work/"recipe.json", recipe_sha256=receipt["recipe"]["sha256"], input_root=work,
                                  source_02=None, source_02_sha256=None, bootstrap_inventory=None, bootstrap_inventory_sha256=None,
                                  miso=miso, miso_sha256=MISO_SHA, ssh_pin_helper=pin_helper, ssh_pin_helper_sha256=PIN_SHA,
                                  through_factory=False, output=destination)

        def import_stopped(factory):
            request = {key:factory[key] for key in ("source02ManifestSHA256","recipeSHA256","layerManifestSHA256")}
            request.update(factoryResultSHA256=file_hash(destination/"factory-result.json"), journalSHA256=args.bootstrap_journal_sha256)
            (job/"share/bottle-request.json").write_text(json.dumps(request)+"\n")
            shutil.copyfile(destination/"factory-result.json", job/"factory-result.json")
            carrier.detach()
            fixture = Path.home()/".local/share/macos-image/ci-fixtures/25G72"
            subprocess.run(["/bin/bash", CI/"checkpoint-builder.sh", target["version"], job, fixture, readonly, "bottles"], check=True)
            carrier.attach()

        result = stage.run(args, guest_import=import_stopped)
        require(result["target"] == target and result["status"] == "complete" and result["baseComplete"] is False and
                result["factoryBootSession"] != result["coldBootSession"] and
                file_hash(destination/"cold-evidence/verify-runtime.json") == result["runtimeReceiptSHA256"] and
                file_hash(destination/"03-bottles/bundle/manifest.json") == result["stopped03ManifestSHA256"],
                "Incomplete stopped 03 cold verification")
        for rel in ("stage-result.json", "03-receipt.json", "cold-evidence/verify-runtime.json", "cold-evidence/stopped.json"):
            shutil.copyfile(destination/rel, job/Path(rel).name)
    completed = {"carrierStamp":list(stamp(job/"share/workspace.sparseimage")[1:]),
                 "stageResultSHA256":file_hash(job/"stage-result.json")}
    with (job/"verified-carrier.json").open("x") as stream:
        json.dump(completed, stream)
        stream.write(chr(10))


if __name__ == "__main__":
    if len(sys.argv) != 6:
        raise SystemExit("Expected a verified producer workspace, private job, receipt, release binary and pin helper")
    src, job, receipt, miso, helper = [Path(arg).resolve(strict=True) for arg in sys.argv[1:]]
    build(src, json_bytes(receipt.read_bytes()), job, miso, helper)
