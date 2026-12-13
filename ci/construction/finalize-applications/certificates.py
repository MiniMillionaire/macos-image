import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess

from source import HERE, TARGETS, apps
from factory_inputs import rooted
from factory_vm import readonly_data
from package_layer import file_hash
from software_common import digest, require
from software_volume import Volume

ROOT = HERE.parents[2]
CONTAINERS = {"System/Library/Keychains/SystemRootCertificates.keychain",
              "System/Library/Keychains/SystemTrustSettings.plist"}
EXPIRED_ROOT = "73C176434F1BC6D5ADF45B0E76E727287C8DE57616C1E6E6141A2B2CBC7D8E4C"


def record(path, name):
    return {"path":name, "bytes":path.stat().st_size, "sha256":file_hash(path)}


def replace(obj, field, value, original):
    return subprocess.check_output(["jq", "--argjson", field, json.dumps(value), obj], input=original)


def qualify(original, new, old_class, new_class, target):
    expected = {"product_version":target["version"], "product_build":target["build"]}
    require(TARGETS.get(target["version"]) == target["build"] and
            original["target"] == new["target"] == old_class["target"] == new_class["target"] == expected and
            len(original["files"]) == len(new["files"]) == len({f["path"] for f in new["files"]}),
            "Certificate profile target or inventory differs")
    changed = []
    for before, after in zip(original["files"], new["files"]):
        require(before["path"] == after["path"] and before["bytes"] == after["bytes"], "Certificate input changed shape")
        if before != after:
            require(before["path"] in CONTAINERS and before.keys() == after.keys() == {"path","bytes","sha256"},
                    "Unexpected certificate input change")
            changed.append(before["path"])
    old = dict(old_class)
    old.pop("snapshot_sha256")
    if old != new_class:
        require(old["selected_count"] == new_class["selected_count"] + 1 and
                len(old["entries"]) == len(new_class["entries"]), "Unexpected classification change")
        changes = [(a,b) for a,b in zip(old["entries"],new_class["entries"]) if a != b]
        require(changes == [({"sha256":EXPIRED_ROOT,"included":True},
                             {"sha256":EXPIRED_ROOT,"excluded":"expired or invalid at classification time"})],
                "Unexpected certificate membership change")
    require(not changed or set(changed) == CONTAINERS, "Incomplete Apple trust-resource correction")
    return changed


def read_plist(*args):
    return plistlib.loads(subprocess.check_output(args, timeout=45))


def verify_detached(disk, snapshot, target, data_uuid):
    with readonly_data(disk, expected_uuid=data_uuid) as (mount, _):
        data_info = read_plist("/usr/sbin/diskutil", "info", "-plist", mount)
        container = data_info["APFSContainerReference"]
        cs = read_plist("/usr/sbin/diskutil", "apfs", "list", "-plist", container)["Containers"]
        system, = [v for c in cs if c["ContainerReference"] == container for v in c["Volumes"] if v.get("Roles") == ["System"]]
        system_info = read_plist("/usr/sbin/diskutil", "info", "-plist", system["DeviceIdentifier"])
        require(system_info["APFSContainerReference"] == container and not system_info["WritableMedia"] and
                not system_info["WritableVolume"] and system_info["GlobalPermissionsEnabled"] is True,
                "Expected the registered guest's read-only System sibling")
        system_scope, data_scope = Volume(Path(system_info["MountPoint"])), Volume(mount)
        try:
            with system_scope.regular("System/Library/CoreServices/SystemVersion.plist") as stream:
                version = plistlib.load(stream)
            require(version["ProductVersion"] == target["version"] and version["ProductBuildVersion"] == target["build"],
                    "Detached System does not match the certificate profile")
            for ref in snapshot["files"]:
                path = ref["path"]
                require(path.startswith("System/Library/") or path == "private/etc/ssl/cert.pem",
                        "Unexpected trust snapshot resource")
                scope = system_scope if path.startswith("System/") else data_scope
                with scope.regular(path) as stream:
                    require(os.fstat(stream.fileno()).st_size == ref["bytes"] and digest(stream) == ref["sha256"],
                            "Detached guest differs from the official certificate profile: " + path)
        finally:
            os.close(system_scope.fd)
            os.close(data_scope.fd)
    return len(snapshot["files"])


def effective_inputs(inputs, evidence, prepared, disk, data_uuid):
    target = prepared["target"]
    profile = ROOT / "config/miso" / target["version"]
    plan_ref = prepared["plans"]["certificates"]
    plan_path = rooted(inputs, plan_ref["path"])
    recipe_path = rooted(inputs, "recipe.json")
    old_plan = apps.upstream.read_json(plan_path)
    folder = plan_path.parent
    snapshot = rooted(folder, old_plan["snapshot"]["path"])
    classification = rooted(folder, old_plan["classification"]["path"])
    require(file_hash(recipe_path) == prepared["source"]["recipeSHA256"] and file_hash(plan_path) == plan_ref["sha256"] and
            record(snapshot,snapshot.name) == old_plan["snapshot"] and record(classification,classification.name) == old_plan["classification"],
            "Original certificate recipe inputs changed")
    old_class = apps.upstream.read_json(classification)
    require(old_class["snapshot_sha256"] == file_hash(snapshot), "Original classification has the wrong snapshot")
    actual_snapshot = profile / "trust-snapshot.json"
    actual_class = profile / "trust-classification.json"
    snap_record = record(actual_snapshot,snapshot.name)
    validated_snapshot = apps.upstream.read_json(actual_snapshot)
    changed = qualify(apps.upstream.read_json(snapshot),validated_snapshot,old_class,apps.upstream.read_json(actual_class),target)
    checked_count = verify_detached(disk, validated_snapshot,target,data_uuid)
    for src,name in ((snapshot,"trust-snapshot.json"),(classification,"trust-classification.json"),
                     (plan_path,"certificates-plan.json"),(recipe_path,"recipe.json")):
        shutil.copyfile(src, evidence / ("original-" + name))
    shutil.copyfile(actual_snapshot,snapshot)
    class_bytes = subprocess.check_output(["jq","--arg","hash",snap_record["sha256"],".snapshot_sha256 = $hash",actual_class])
    classification.write_bytes(class_bytes)
    orig_plan = plan_path.read_bytes()
    expr = ".snapshot=$refs.snapshot | .classification=$refs.classification"
    plan_path.write_bytes(replace(expr,"refs",{"snapshot":snap_record,"classification":record(classification,classification.name)},orig_plan))
    require(replace(expr,"refs",old_plan,plan_path.read_bytes()) == orig_plan, "Unrelated CA plan fields changed")
    effective = record(plan_path, plan_ref["path"])
    orig = recipe_path.read_bytes()
    expr = '(.steps[] | select(.stage=="certificates") | .files.plan)=$plan'
    recipe_path.write_bytes(replace(expr,"plan",effective,orig))
    require(replace(expr,"plan",plan_ref,recipe_path.read_bytes()) == orig, "Unrelated recipe content changed")
    for src,name in ((plan_path,"certificates-plan.json"),(recipe_path,"recipe.json"),(classification,"trust-classification.json")):
        shutil.copyfile(src,evidence / ("effective-" + name))
    result = {"schemaVersion":1,"target":target,"originalRecipeSHA256":prepared["source"]["recipeSHA256"],
              "effectiveRecipeSHA256":file_hash(recipe_path),"originalPlanSHA256":plan_ref["sha256"],
              "effectivePlanSHA256":effective["sha256"],"profileSnapshotSHA256":snap_record["sha256"],
              "profileClassificationSHA256":file_hash(actual_class),"effectiveClassificationSHA256":file_hash(classification),
              "changedSnapshotPaths":changed,"detachedSnapshotVerified":True,"verifiedSnapshotFiles":checked_count,
              "verifiedSnapshotSHA256":snap_record["sha256"]}
    apps.upstream.write_result(evidence / "certificate-inputs.json",result)
    return effective, result
