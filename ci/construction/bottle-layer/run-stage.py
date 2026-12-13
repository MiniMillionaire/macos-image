#!/usr/bin/env python3
"""Build and cold-verify the ordinary Base bottles stage of a stopped, pinned 02 bundle."""
import argparse
import gzip
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import uuid

from approve_source import checked_json, check_post, qualify
from factory_inputs import create_policy, prepare, save
from factory_vm import boot_stage, command, readonly_data
from package_layer import file_hash, package
from software_common import json_bytes, regular_input, require


def load(path):
    with regular_input(path) as stream:
        return json_bytes(stream.read())


def privileged(*command_line, **options):
    prefix = [os.environ["MISO_ROOT_COMMAND"]] if os.environ.get("MISO_ROOT_COMMAND") else ["/usr/bin/sudo","-n"]
    return command(*prefix, *command_line, **options)


def return_output(path):
    privileged("/usr/sbin/chown", "-R", "-P", "-h", f"{os.getuid()}:{os.getgid()}", path)


def copy_evidence(path, destination, expected, privileged_source, allow_privileged=True):
    require(not os.path.lexists(destination), "Existing handoff copy")
    try:
        with regular_input(path):
            pass
    except PermissionError:
        if not allow_privileged:
            raise
        require(path == privileged_source and path.name in {"journal.json", "manifest.json", "bootstrap-payload.json"},
                "Privileged checkpoint reads require a fixed release artifact")
        for component in (path.parent, path):
            privileged("/bin/test", "!", "-L", component)
        privileged("/bin/test", "-f", path)
        actual = privileged("/usr/bin/shasum", "-a", "256", path, stdout=subprocess.PIPE).stdout.split()[0].decode()
        require(actual == expected, "Protected checkpoint digest differs")
        privileged("/usr/bin/install", "-o", "root", "-m", "0400", path, destination)
        copied = privileged("/usr/bin/shasum", "-a", "256", destination, stdout=subprocess.PIPE).stdout.split()[0].decode()
        require(copied == expected, "Protected checkpoint changed during export")
        privileged("/usr/sbin/chown", "-h", f"{os.getuid()}:{os.getgid()}", destination)
    else:
        command("/bin/cp", "-c", path, destination)
    require(file_hash(destination) == expected, "Bootstrap handoff digest differs")
    return destination


def system_state(bundle, allow_privileged=True):
    files = [bundle/name for name in ("manifest.json","disk.img","aux.bin","machine-identifier.bin","hardware-model.bin")]
    try:
        rows = [[v.st_dev, v.st_ino, v.st_size, v.st_mtime_ns, v.st_ctime_ns] for v in (p.lstat() for p in files)]
        return rows if allow_privileged else [row[1:] for row in rows]
    except PermissionError:
        if not allow_privileged:
            raise
        return privileged("/usr/bin/stat", "-f", "%d %i %z %.9Fm %.9Fc", *files, stdout=subprocess.PIPE).stdout.decode().splitlines()


def export_disk(miso, bundle, snapshot, expected_manifest, allow_privileged=True):
    receipt_file = snapshot.parent / (snapshot.name + "-export.json")
    require(not os.path.lexists(snapshot), "Existing export workspace")
    with receipt_file.open("xb") as stream:
        execute = privileged if allow_privileged else command
        execute(miso, "bundle", "export-tart", bundle, "--output", snapshot, stdout=stream)
    if allow_privileged:
        return_output(snapshot)
    export = load(receipt_file)
    require(not export["vmStarted"] and export["sourceManifest"]["sha256"] == expected_manifest, "Tart export has wrong parent")
    records = {entry["path"]:entry for entry in export["files"]}
    require(set(records) == {"config.json","disk.img","nvram.bin"}, "Unexpected Tart export files")
    return snapshot/"vm", records["disk.img"]["sha256"]


def private_vm(env, tart, source, name):
    root = Path(env["TART_HOME"])/"vms"
    root.mkdir(parents=True, exist_ok=True)
    dest = root / name
    dest.mkdir()
    for filename in ("config.json","disk.img","nvram.bin"):
        command("/bin/cp", "-c", source/filename, dest/filename)
        require(not os.path.samefile(source/filename, dest/filename), "Tart image overlaps its source")
    command(tart, "set", name, "--random-mac", env=env, stdout=subprocess.DEVNULL)
    return dest/"disk.img"


def read_guest_result(evidence, name, operation):
    result = load(evidence / (name + ".json"))
    journal_name = "install-journal.json" if name == "install-guest" else "runtime-journal.json"
    journal = load(evidence / journal_name)
    require(journal["status"] == "complete" and journal["operation"] == operation and journal["result"] == result,
            "Typed MISO guest result differs from its journal")
    return result


def guest_evidence(evidence, selection, policy, factory):
    rt = read_guest_result(evidence, "verify-runtime", "verify-runtime-bottles")
    expected = {f["name"]:f["version"] + ("_" + str(f["revision"]) if f["revision"] else "")
                for f in (p["formula"] for p in selection["payloads"])}
    target = policy["target"]
    boot = str(uuid.UUID((evidence/"boot-session").read_text().strip()))
    require(rt["target"] == target and str(uuid.UUID(rt["bootSession"])) == boot and rt["installed"] == expected and
            rt["selectionSHA256"] == policy["pins"]["selection"] and {"clang","sdk","linkage"} <= rt["probes"].keys(),
            "Wrong typed guest runtime identity or selected software")
    if factory:
        result = read_guest_result(evidence, "install-guest", "guest-base-bottles")
        require(result["target"] == target and str(uuid.UUID(result["bootSession"])) == boot and
                result["selectionSHA256"] == rt["selectionSHA256"] and result["installed"] == expected and
                set(result["postInstalled"]) == set(policy["postInstall"]), "Wrong typed guest installation")
    data = plistlib.loads((evidence/"data.plist").read_bytes())
    require(data["GlobalPermissionsEnabled"] is True, "Guest Data ownership is disabled")
    post = load(evidence/"postinstall.json")
    bottles = {"target":target, "verified":len(expected), "actual":expected, "missing":"", "formalBaseComplete":False}
    runtime = dict(target, bootSession=boot, actual=expected, missing="", linkage=rt["probes"]["linkage"], postInstall=post, baseComplete=False)
    check_post(runtime, bottles, expected, {"target":target, "postInstall":policy["postInstall"]}, policy)
    return bottles, runtime, boot, str(uuid.UUID(data["VolumeUUID"]))


def native_snapshot(mount, control, phase):
    from native_inventory import inventory
    with gzip.open(control/(phase+".jsonl.gz"), "xt", compresslevel=3) as stream:
        counts = inventory(mount, stream)
    save(control/(phase+"-counts.json"), counts)


def receipt(work, control, evidence, policy, target, roots, boot, data_id):
    pins = policy["pins"]
    artifacts = {p.name:file_hash(p) for p in control.iterdir()}
    proof = {"kind":"application-software-factory","stage":"base-bottles","phase":"03-bottles","target":target,
             "pins":pins,"roots":roots,"installed":policy["bottleCount"],"postInstall":policy["postInstall"],
             "guestExit":0,"guestOwnershipEnabled":True,"guestDataUUID":data_id,"bootSession":boot,
             "factoryStopped":True,"originalSourceUnchanged":True,"formalBaseComplete":False,
             "source02ManifestSHA256":pins["source02Manifest"],"bootstrapDiskSHA256":pins["bootstrapDisk"],
             "factoryCommandSHA256":pins["installer"],"selectionSHA256":pins["selection"],
             "recipeSHA256":pins["recipe"],"resolutionSHA256":pins["resolution"],"artifacts":artifacts,
             "evidence":{str(p.relative_to(work)):file_hash(p) for p in
                         [*control.iterdir(), work/"factory-command.json", evidence/"stopped.json", evidence/"verify-runtime.json",
                          evidence/"install-guest.json", evidence/"install-journal.json", evidence/"runtime-journal.json",
                          evidence/"postinstall.json", evidence/"data.plist"]}}
    path = work/"source-receipt.json"
    save(path, proof)
    return path


def checkpoint_inputs(args, handoff, allow_privileged=True):
    standalone = [args.source_02, args.source_02_sha256, args.bootstrap_inventory, args.bootstrap_inventory_sha256]
    if args.bootstrap_journal is None:
        require(all(standalone) and args.bootstrap_journal_sha256 is None, "Provide the pinned 02 bundle and inventory, or the signed-off checkpoint journal")
        copy_evidence(args.source_02/"manifest.json", handoff/"manifest.json", args.source_02_sha256, args.source_02/"manifest.json", allow_privileged)
        args.bootstrap_inventory = copy_evidence(args.bootstrap_inventory, handoff/"bootstrap-payload.json", args.bootstrap_inventory_sha256,
                                                 args.source_02.parent/"bootstrap-payload.json", allow_privileged)
        return
    require(args.bootstrap_journal_sha256 and not any(standalone), "Supply one authenticated bootstrap input form")
    saved_journal = copy_evidence(args.bootstrap_journal, handoff/"journal.json", args.bootstrap_journal_sha256,
                                  args.bootstrap_journal.parent/"journal.json", allow_privileged)
    journal = checked_json(saved_journal, args.bootstrap_journal_sha256)
    result = journal["result"]
    recipe = checked_json(args.recipe, args.recipe_sha256)
    require(journal["operation"] == "base-build-bootstrap" and journal["status"] == "complete" and
            result["target"] == recipe["target"] and result["recipeSHA256"] == args.recipe_sha256 and
            result["bundle"] == "02-bootstrap/bundle" and result["stages"] == ["base-static", "base-bootstrap"] and
            all(result[field] is False for field in ("vmStarted", "baseComplete", "runtimeVerified")),
            "Expected a completed, stopped bootstrap checkpoint for the release recipe")
    evidence = result["checkpoint"]["evidence"]
    records = {i["path"]:i for i in evidence}
    require(len(records) == len(evidence), "Duplicate bootstrap evidence")
    root = args.bootstrap_journal.parent
    for path in ("02-bootstrap/bundle/manifest.json","02-bootstrap/bootstrap-payload.json"):
        copied = copy_evidence(root/path, handoff/Path(path).name, records[path]["sha256"], root/path, allow_privileged)
        require(copied.stat().st_size == records[path]["bytes"], "Bootstrap checkpoint artifact size differs")
    args.source_02 = root/result["bundle"]
    args.source_02_sha256 = records["02-bootstrap/bundle/manifest.json"]["sha256"]
    args.bootstrap_inventory = handoff/"bootstrap-payload.json"
    args.bootstrap_inventory_sha256 = records["02-bootstrap/bootstrap-payload.json"]["sha256"]


def run(args, guest_import=None):
    host_privileged = guest_import is None
    require(os.getuid() != 0, "Run Tart as the logged-in build user")
    require(":" not in str(args.output) and all(ord(c) >= 32 for c in str(args.output)), "Invalid Tart share directory")
    require(file_hash(args.miso) == args.miso_sha256 and file_hash(args.ssh_pin_helper) == args.ssh_pin_helper_sha256,
            "Wrong MISO binary or public-key inspection helper")
    command("/usr/bin/codesign", "--verify", "--strict", args.miso)
    actions = [(["install-guest"], ["--selection-sha256"]), (["verify-runtime"], ["--selection-sha256"])]
    if not args.through_factory:
        actions.append((["install"], ["--software-layer-recipe", "--software-layer-sha256"]))
    for part, flags in actions:
        help_text = command(args.miso, "base", "bottles", *part, "--help", stdout=subprocess.PIPE).stdout.decode()
        require(all(flag in help_text for flag in flags), "Required typed MISO commands are unavailable")
    source_root = args.bootstrap_journal.parent if args.bootstrap_journal else args.source_02
    require(source_root and not args.output.is_relative_to(source_root) and not source_root.is_relative_to(args.output), "Output overlaps the 02 source")
    args.output.mkdir(mode=0o700)
    work = args.output
    handoff = work/"handoff"
    handoff.mkdir()
    checkpoint_inputs(args, handoff, host_privileged)
    shared = work/"shared"
    recipe, selection, resolution, bottles, formula_args = prepare(args, shared, args.input_root or args.recipe.parent, work)
    roots = (shared/"roots").read_text().splitlines()
    source_state = system_state(args.source_02, host_privileged)
    key_source = importlib.util.spec_from_file_location("miso_ci_bootstrap_pin", args.ssh_pin_helper)
    key_helper = importlib.util.module_from_spec(key_source)
    key_source.loader.exec_module(key_helper)
    env = dict(os.environ, TART_HOME=str(work/"tart"), TART_NO_AUTO_PRUNE="1")
    tart = shutil.which("tart")
    require(tart, "Tart is required on the Apple Silicon runner")
    factory_source, disk_sha = export_disk(args.miso, args.source_02, work/"bootstrap-export", args.source_02_sha256, host_privileged)
    policy = create_policy(args, work, shared, recipe, selection, disk_sha)
    policy_path = work/"policy.json"
    save(policy_path, policy)
    control = work/"control"
    control.mkdir()
    with readonly_data(factory_source/"disk.img", work, key_helper) as (mount, before_uuid):
        native_snapshot(mount, control, "before")
    factory_disk = private_vm(env, tart, factory_source, "factory")
    evidence = work/"factory-evidence"
    boot_stage(tart, env, "factory", factory_disk, args.ssh_pin_helper, shared, evidence, "factory")
    installed, runtime, boot_id, data_id = guest_evidence(evidence, selection, policy, True)
    require(before_uuid == data_id, "Unexpected factory Data volume")
    save(control/"bottle-result.json", installed)
    save(control/"runtime.json", runtime)
    require(system_state(args.source_02, host_privileged) == source_state, "Immutable 02 parent changed")
    with readonly_data(factory_disk, work, key_helper, expected_uuid=data_id) as (mount, _):
        native_snapshot(mount, control, "after")
        source_receipt = receipt(work, control, evidence, policy, recipe["target"], roots, boot_id, data_id)
        source_sha = file_hash(source_receipt)
        evidence_dir = work/"qualification"
        evidence_dir.mkdir()
        approval = qualify(policy_path, file_hash(policy_path), source_receipt, source_sha, mount, evidence_dir)
        save(evidence_dir/"approval.json", approval)
        layer = work/"software-layer"
        layer.mkdir()
        layer_sha = package(mount, source_receipt, source_sha, evidence_dir, layer)
    factory_stage = {"status":"complete", "stage":"bottle-factory", "target":recipe["target"], "source02ManifestSHA256":args.source_02_sha256,
                     "recipeSHA256":args.recipe_sha256, "layerManifestSHA256":layer_sha, "sourceReceiptSHA256":source_sha,
                     "factoryBootSession":boot_id,"originalsUnchanged":True,"baseComplete":False}
    save(work/"factory-result.json", factory_stage)
    for directory in (factory_disk.parent, work/"bootstrap-export"):
        shutil.rmtree(directory)
    if args.through_factory:
        return factory_stage
    stage = work/"03-bottles"
    require(not os.path.lexists(stage), "Existing 03 destination")
    if guest_import is None:
        with (work/"03-receipt.json").open("xb") as stream:
            privileged(args.miso, "base", "bottles", "install", "--source", args.source_02, "--resolution", resolution.parent,
                    "--bottles", bottles, *formula_args, "--post-install", "--software-layer", layer,
                    "--software-layer-sha256", layer_sha, "--software-layer-recipe", args.recipe, "--output", stage, stdout=stream)
        return_output(stage)
    else:
        guest_import(factory_stage)
    stage_receipt = load(work/"03-receipt.json")
    journal = load(stage/"journal.json")
    if guest_import is not None:
        bound = stage_receipt["details"]["softwareFactory"]
        require(bound["manifestSHA256"] == layer_sha and bound["recipeSHA256"] == args.recipe_sha256 and
                bound["selectionSHA256"] == policy["pins"]["selection"] and bound["sourceReceiptSHA256"] == source_sha and
                stage_receipt["details"]["detachedPayloadVerified"] is True, "Guest imported a different software layer")
    require(journal["operation"] == "base-bottles" and journal["status"] == "complete" and journal["result"] == stage_receipt and
            stage_receipt["target"] == recipe["target"] and stage_receipt["sourceManifest"]["sha256"] == args.source_02_sha256 and
            stage_receipt["originalsUnchanged"] is True and stage_receipt["vmStarted"] is False and
            stage_receipt["baseComplete"] is False and stage_receipt["runtimeVerified"] is False, "Incomplete stopped 03 operation")
    target = stage/"bundle"
    target_state = system_state(target, host_privileged)
    cold_source, cold_disk_sha = export_disk(args.miso, target, work/"03-export", file_hash(target/"manifest.json"), host_privileged)
    cold_disk = private_vm(env, tart, cold_source, "cold")
    cold_evidence = work/"cold-evidence"
    boot_stage(tart, env, "cold", cold_disk, args.ssh_pin_helper, shared, cold_evidence, "cold")
    _, _, cold_boot, cold_data = guest_evidence(cold_evidence, selection, policy, False)
    require(cold_data == data_id and cold_boot != boot_id and target_state == system_state(target, host_privileged) and source_state == system_state(args.source_02, host_privileged),
            "Cold run reused the factory or modified an immutable image")
    status = {"stage":"base-bottles","target":recipe["target"],"status":"complete","vmStartedDuringImport":False,
              "source02ManifestSHA256":args.source_02_sha256,"layerManifestSHA256":layer_sha,"factoryBootSession":boot_id,
              "coldBootSession":cold_boot,"coldDiskSHA256":cold_disk_sha,"runtimeReceiptSHA256":file_hash(cold_evidence/"verify-runtime.json"),
              "stopped03ManifestSHA256":file_hash(target/"manifest.json"),"baseComplete":False}
    for directory in (work/"tart", work/"03-export"):
        shutil.rmtree(directory)
    save(work/"stage-result.json", status)
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bootstrap-journal", "source-02", "recipe", "bootstrap-inventory", "miso", "ssh-pin-helper"):
        needed = name in {"recipe", "miso", "ssh-pin-helper"}
        parser.add_argument("--"+name, type=lambda path:Path(os.path.abspath(path)), required=needed)
        parser.add_argument("--"+name+"-sha256", required=needed)
    parser.add_argument("--through-factory", action="store_true", help="Return the verified application layer before importing a stopped 03 target")
    parser.add_argument("--input-root", type=lambda path:Path(path).resolve(strict=True))
    parser.add_argument("--output", type=lambda path:Path(path).resolve(), required=True)
    try:
        print(json.dumps(run(parser.parse_args()), sort_keys=True))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
