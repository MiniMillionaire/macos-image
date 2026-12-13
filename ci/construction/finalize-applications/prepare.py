import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from source import apps
from carrier_stage import private_carrier, stamp
from factory_inputs import rooted
from factory_vm import command, clone_probe
from package_layer import file_hash
from software_common import require


def copy_record(source, root, record, destination=None):
    relative = record["path"]
    path = rooted(source, relative)
    require(path.is_file() and path.stat().st_size == record["bytes"] and file_hash(path) == record["sha256"],
            "Final stage input differs: " + relative)
    target = rooted(root, destination or relative)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copyfile(path, target)
    require(file_hash(target) == record["sha256"], "Final stage input changed while copying")
    return target


def restore_from_source(path, target, previous, expected):
    before = stamp(previous)
    clone_probe(previous, target)
    source_hash = hashlib.sha256()
    restored = 0
    with path.open("rb") as original, target.open("r+b") as copy:
        require(os.fstat(original.fileno()).st_size == os.fstat(copy.fileno()).st_size, "Recovery disk size differs")
        while block := original.read(1 << 20):
            source_hash.update(block)
            offset = copy.tell()
            if copy.read(len(block)) != block:
                copy.seek(offset)
                copy.write(block)
                restored += len(block)
    require(stamp(previous) == before and source_hash.hexdigest() == expected, "Original or recovery disk changed")
    return restored


def prepare(job, producer, bottle, app, identity, data, reuse=None):
    inputs = job / "inputs"
    inputs.mkdir()
    evidence = job / "evidence"
    evidence.mkdir()
    if reuse:
        prior = apps.upstream.read_json(rooted(reuse, "prepared.json"))
        stop = apps.upstream.read_json(rooted(reuse, "guest/stopped.json"))
        require(prior["source"] == identity and stop["State"] == "stopped" and stop["Running"] is False and
                not (reuse / "guest-complete.json").exists(), "Expected a stopped incomplete child of the same 07")
    (evidence / "application-checkpoint.json").write_bytes(data)
    media = rooted(producer, "share/workspace.sparseimage")
    home = job / "tart"
    image = home / "vms/base"
    image.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="source-", dir=job) as tmp:
        scratch = Path(tmp)
        (scratch / "share").mkdir()
        require(media.stat().st_dev == scratch.stat().st_dev, "Source and private carrier must share an APFS volume")
        with private_carrier(media, scratch, bottle["carrier"]["volumeUUID"]) as carrier:
            work = carrier.mount / "work"
            recipe_file = rooted(work, "recipe.json")
            require(file_hash(recipe_file) == identity["recipeSHA256"], "Finalizer recipe differs")
            shutil.copyfile(recipe_file, inputs / "recipe.json")
            recipe = apps.upstream.read_json(recipe_file)
            require(recipe["target"] == app["result"]["target"] and recipe["username"] == "admin", "Unexpected Base recipe")
            refs = {}
            for name in ("settings", "certificates", "ruby", "packages"):
                step, = [item for item in recipe["steps"] if item["stage"] == name]
                ref = step["files"]["plan"]
                copied = copy_record(work, inputs, ref)
                plan = apps.upstream.read_json(copied)
                require(plan["target"] == recipe["target"], "Plan target differs")
                refs[name] = ref
                if name == "certificates":
                    relative = step["directories"]["inputs"]
                    require(rooted(work, relative) == rooted(work, ref["path"]).parent, "Unexpected CA input root")
                    for key in ("snapshot", "classification"):
                        copy_record(rooted(work, relative), copied.parent, plan[key])
            first = rooted(carrier.mount, app["result"]["stoppedFactory"])
            disk = rooted(first, "disk.img")
            required = 0 if reuse else disk.stat().st_blocks * 512
            require(shutil.disk_usage(job).free > required + 10 * 1024**3,
                    "Insufficient free space for the sparse final candidate")
            state = {}
            for name in ("config.json", "nvram.bin", "disk.img"):
                path, target = rooted(first, name), image / name
                original = stamp(path)
                baseline = rooted(reuse, "baseline-07/" + name) if reuse else None
                if baseline and baseline.exists():
                    require(file_hash(baseline) == prior["files"][name], "Verified 07 recovery baseline changed")
                    clone_probe(baseline, target)
                    target.chmod(0o600)
                elif reuse and name == "disk.img":
                    restored = restore_from_source(path, target, rooted(reuse, "tart/vms/base/disk.img"), prior["files"][name])
                    apps.upstream.write_result(evidence / "recovery.json", {"previous":reuse.name,
                        "restoredBytes":restored, "sourceDiskSHA256":prior["files"][name], "source":identity})
                elif name == "disk.img":
                    with target.open("xb") as output:
                        output.truncate(original[2])
                        command("/bin/dd", "if=" + str(path), "bs=256k", "conv=notrunc,sparse", stdout=output)
                else:
                    command("/bin/cp", "-p", path, target)
                require(not path.samefile(target) and stamp(path) == original and path.stat().st_size == target.stat().st_size,
                        "Stopped application disk changed during sparse copy")
                state[name] = file_hash(target)
                expected = prior["files"][name] if reuse and name == "disk.img" else file_hash(path)
                require(expected == state[name], "Copied Tart file differs from source")
    require(list(stamp(media)[1:]) == app["result"]["carrierStamp"], "Original application disk changed during preparation")
    baseline = job / "baseline-07"
    baseline.mkdir(mode=0o700)
    for name, expected in state.items():
        clone_probe(image / name, baseline / name)
        (baseline / name).chmod(0o400)
        require(file_hash(baseline / name) == expected, "Read-only 07 recovery baseline differs")
    metadata = {"source":identity, "target":recipe["target"], "plans":refs, "files":state}
    apps.upstream.write_result(job / "prepared.json", metadata)
    return metadata
