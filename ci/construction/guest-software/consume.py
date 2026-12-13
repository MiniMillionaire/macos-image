#!/usr/bin/env python3
import argparse
import fcntl
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
BOTTLES = HERE.parent / "bottle-layer"
sys.path.insert(0, str(BOTTLES))
from carrier_stage import PIN_SHA, private_carrier, stamp
from factory_inputs import rooted
from factory_vm import boot_stage, command
from package_layer import file_hash
from software_common import json_bytes, regular_input, require

MISO_SHA = "c8ab3082d31f7b297a8110f70c7197742288c475b2ba9f60ac23dd100381a0c7"
STAGES = ("ruby", "packages", "taps", "gcm")


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


upstream = module("bootstrap_consumer", BOTTLES/"consume-checkpoint.py")
images = module("bottle_stage", BOTTLES/"run-stage.py")


def source_checkpoint(runs, run, attempt, actor):
    info = json_bytes(upstream.api(f"actions/runs/{run}/attempts/{attempt}"))
    upstream.check_run(info, run, attempt, actor, ".github/workflows/bottle-checkpoint.yml",
                       ("workflow_dispatch", "workflow_run"))
    name = f"bottles-{run}-{attempt}"
    data, artifact, _ = upstream.artifact_bytes(info, [(name, name)], "bottle-checkpoint.json")
    receipt = json_bytes(data)
    source, request = receipt["sourceRun"], receipt["request"]
    require(all(re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*", x) for x in (source, request)) and
            receipt["workspace"] == f"runs/{source}/bottles/{request}", "Unexpected retained bottle location")
    job = rooted(runs, f"{source}/bottles/{request}")
    with regular_input(rooted(job.parent, "bottle-checkpoint.json")) as stream:
        require(stream.read() == data, "Local bottle checkpoint differs from GitHub")
    bootstrap = upstream.read_json(rooted(job, "bootstrap-checkpoint.json"))
    binding = {key:receipt[key] for key in ("bootstrapArtifactID","bootstrapCheckpointSHA256","sourceRevision",
                                            "sourceRun","parent","recipe","journal","misoSHA256","pinHelperSHA256")}
    upstream.check_result(job, bootstrap, binding, receipt)
    require(receipt["schemaVersion"] == 1 and receipt["recipe"] == bootstrap["recipe"] and
            receipt["parent"] == bootstrap["parent"] and receipt["sourceRevision"] == bootstrap["revision"] and
            receipt["carrier"]["path"] == "share/workspace.sparseimage" and
            receipt["carrier"]["bundle"] == "work/bottle-stage/03-bottles/bundle", "Bottle checkpoint binding differs")
    return job, receipt, {"sourceRun":f"{run}-{attempt}", "artifactID":artifact,
                          "checkpointSHA256":hashlib.sha256(data).hexdigest()}


def input_members(name, plan):
    paths = {"plan.json"}
    if name == "ruby":
        paths.add("resolution.json")
        paths.update("definitions/" + b["version"] for b in plan["builds"])
        paths.update(f["path"] for b in plan["builds"] for f in b["sources"])
    elif name == "packages":
        for pkg in (plan["bundler"], *plan["npm"]):
            paths.update(pkg[k]["path"] for k in ("metadata", "payload"))
    elif name == "taps":
        paths.add(plan["archive"]["path"])
        for tap in plan["taps"]:
            paths.add("resources/" + tap["resource"] + "/" + tap["path"])
            paths.update(f["payload"]["path"] for f in tap["formulas"])
    else:
        paths.update(plan[k]["path"] for k in ("recipe", "package", "metadata"))
    return sorted(paths)


def pack_input(name, inputs, plan, shared):
    members = input_members(name, plan)
    for rel in members:
        rooted(inputs, rel)
    archive = shared/(name+".pax")
    command("/usr/bin/tar", "-cf", archive, "--format", "pax", "--no-mac-metadata", "--no-xattrs", "--no-acls",
            "--no-fflags", "-C", inputs, *members)
    (shared/(name+".sha256")).write_text(file_hash(archive)+"\n")


def prepare(work, receipt, miso, shared):
    shared.mkdir()
    recipe_path = rooted(work, "recipe.json")
    recipe = upstream.read_json(recipe_path)
    require(file_hash(recipe_path) == receipt["recipe"]["sha256"] and recipe["target"] == receipt["result"]["target"] and
            recipe["username"] == "admin", "Retained recipe differs")
    shutil.copyfile(recipe_path, shared/"recipe.json")
    (shared/"recipe.sha256").write_text(file_hash(recipe_path)+"\n")
    shutil.copyfile(miso, shared/"miso")
    (shared/"miso.sha256").write_text(MISO_SHA+"\n")
    (shared/"guest-software").mkdir()
    for name in ("run.py", "stages.py", "probe.rb", "compile-control.sh"):
        shutil.copyfile(HERE/name, shared/"guest-software"/name)
    (shared/"bottle-layer").mkdir()
    shutil.copyfile(BOTTLES/"software_common.py", shared/"bottle-layer/software_common.py")
    for n in ("guest-stage.sh", "transfer.py", "check-runtime.py"):
        shutil.copyfile(HERE/n, shared/n)
    selection = rooted(work, "bottle-stage/shared/selection.json")
    shutil.copyfile(selection, shared/"selection.json")
    (shared/"selection.sha256").write_text(file_hash(selection)+"\n")
    plans = {}
    for name in STAGES:
        step, = [s for s in recipe["steps"] if s["stage"] == name]
        inputs = rooted(work, step["directories"]["inputs"])
        ref = step["files"]["plan"]
        plan_file = rooted(work, ref["path"])
        require(plan_file == inputs/"plan.json" and file_hash(plan_file) == ref["sha256"] and
                plan_file.stat().st_size == ref["bytes"], "Retained stage plan differs")
        plan = json_bytes(subprocess.check_output([miso,"base",name,"verify","--inputs",inputs,"--plan",plan_file]))
        require(plan == upstream.read_json(plan_file) and plan["target"] == recipe["target"], "Verified stage plan differs")
        pack_input(name, inputs, plan, shared)
        plans[name] = (ref["sha256"], plan)
    return plans


def validate_guest(receipt, source_runtime, plans, evidence, cold):
    session = str(uuid.UUID((evidence/"boot-session").read_text().strip()))
    base = upstream.read_json(evidence/"source-runtime.json")
    target = receipt["result"]["target"]
    require(base["target"] == target and base["selectionSHA256"] == source_runtime["selectionSHA256"] and
            base["installed"] == source_runtime["installed"] and str(uuid.UUID(base["bootSession"])) == session and
            session != str(uuid.UUID(source_runtime["bootSession"])), "Application factory has a different bottle baseline")
    request = {}
    for name in STAGES:
        document = upstream.read_json(evidence/(name+".json"))
        require(document["stage"] == name and document["target"] == target and document["planSHA256"] == plans[name][0] and
                document["recipeSHA256"] == receipt["recipe"]["sha256"] and document["misoSHA256"] == MISO_SHA and
                document["bootSession"] == session and document["baseComplete"] is False, "Guest stage receipt differs")
        request[name] = document["result"]
    runtime = upstream.read_json(cold/"runtime.json")
    second = str(uuid.UUID((cold/"boot-session").read_text().strip()))
    require(second != session and runtime["target"] == target and runtime["rubies"] == request["ruby"]["probes"] and
            runtime["bundler"] == request["packages"]["bundler"] and runtime["tools"] == request["packages"]["offlineInstallControls"] and
            runtime["installed"] == request["taps"]["installed"] and runtime["tapRevisions"] == request["taps"]["tapRevisions"] and
            runtime["gcm"] == request["gcm"]["runtimeVersion"] and runtime["gitConfigurationVerified"] and
            not request["gcm"]["packagePostinstallExecuted"] and not request["gcm"]["vendorPackageReceiptInstalled"],
            "Cold application runtime differs from its installation receipts")
    return session, second


def build(source, receipt, job, miso, pin):
    desc = receipt["carrier"]
    original = rooted(source, desc["path"])
    require(list(stamp(original)[1:]) == desc["stamp"], "Stopped source carrier changed")
    (job/"share").mkdir()
    with private_carrier(original, job, desc["volumeUUID"]) as carrier:
        work = carrier.mount/"work"
        shared = job/"inputs"
        plans = prepare(work, receipt, miso, shared)
        baseline = upstream.read_json(source/"verify-runtime.json")
        require(file_hash(shared/"selection.json") == baseline["selectionSHA256"], "Wrong 03 bottle selection")
        bundle = rooted(carrier.mount, desc["bundle"])
        manifest = receipt["result"]["stopped03ManifestSHA256"]
        require(file_hash(bundle/"manifest.json") == manifest, "Wrong stopped 03 manifest")
        home = carrier.mount/"application-factory"
        home.mkdir(mode=0o700)
        env = dict(os.environ, TART_HOME=str(home), TART_NO_AUTO_PRUNE="1")
        tart = shutil.which("tart")
        require(tart is not None, "Tart executable is unavailable")
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            exported, disk_sha = images.export_disk(miso, bundle, Path(tmp)/"export", manifest, allow_privileged=False)
            require(disk_sha == receipt["result"]["coldDiskSHA256"], "Stopped 03 disk differs")
            disk = images.private_vm(env, tart, exported, "factory")
        run = job/"factory"
        boot_stage(tart, env, "factory", disk, pin, shared, run, "applications", self_shutdown=True,
                   files=["source-runtime.json","boot-session",*[n+".json" for n in STAGES]])
        source_state = stamp(disk)
        command(tart, "clone", "factory", "cold", env=env)
        second = home/"vms/cold/disk.img"
        require(not disk.samefile(second), "Cold clone overlaps factory")
        cold = job/"cold"
        boot_stage(tart, env, "cold", second, pin, shared, cold, "runtime", self_shutdown=True,
                   files=["runtime.json","boot-session"])
        require(stamp(disk) == source_state, "Cold verification modified the stopped factory disk")
        first, last = validate_guest(receipt, baseline, plans, run, cold)
        command(tart, "delete", "cold", env=env)
        require(file_hash(bundle/"manifest.json") == manifest, "Factory overwrote the original 03 manifest")
    return {"target":receipt["result"]["target"], "source03ManifestSHA256":manifest, "source03DiskSHA256":disk_sha,
            "recipeSHA256":receipt["recipe"]["sha256"], "misoSHA256":MISO_SHA, "factoryBootSession":first,
            "coldBootSession":last, "stages":{n:file_hash(run/(n+".json")) for n in STAGES},
            "coldRuntimeSHA256":file_hash(cold/"runtime.json"), "carrierStamp":list(stamp(job/"share/workspace.sparseimage")[1:]),
            "stoppedFactory":"application-factory/vms/factory", "stage":"base-applications", "baseComplete":False}


def continue_once(source, request, binding, retry, construct):
    slot = source/"applications"
    slot.mkdir(mode=0o700, exist_ok=True)
    require(slot.resolve() == slot, "Redirected application checkpoint slot")
    lock = os.open(slot/".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock,"r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        marker = slot/"application-checkpoint.json"
        if os.path.lexists(marker):
            prior = upstream.read_json(marker)
            require(re.fullmatch(r"(?:local-)?[1-9][0-9]*-[1-9][0-9]*",prior["request"]) and
                    prior["source"]["checkpointSHA256"] == binding["checkpointSHA256"] and
                    prior["source"]["implementationSHA256"] == binding["implementationSHA256"], "Retained result points to a different source")
            saved = rooted(slot, prior["request"])
            require(list(stamp(rooted(saved,"share/workspace.sparseimage"))[1:]) == prior["result"]["carrierStamp"] and
                    file_hash(rooted(saved,"cold/runtime.json")) == prior["result"]["coldRuntimeSHA256"] and
                    all(file_hash(rooted(saved,"factory/"+s+".json")) == prior["result"]["stages"][s] for s in STAGES),
                    "Retained application verification changed")
        else:
            require(retry or not any(p.is_dir() for p in slot.iterdir()), "Earlier application attempt is incomplete")
            job = slot/request
            job.mkdir(mode=0o700)
            result = construct(job)
            upstream.write_result(marker, {"schemaVersion":1, "request":request, "source":binding, "result":result})
        return marker


def main():
    parser = argparse.ArgumentParser()
    for key in ("run","attempt"):
        parser.add_argument("--"+key, type=int, required=True)
    for key in ("runs-directory","miso"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--request", required=True)
    parser.add_argument("--receipt-path", type=Path, required=True)
    parser.add_argument("--retry-incomplete", action="store_true")
    args = parser.parse_args()
    request = args.request
    helper = BOTTLES/"guest-public-key.py"
    require(re.fullmatch(r"(?:local-)?[1-9][0-9]*-[1-9][0-9]*", request) and os.geteuid() != 0 and
            file_hash(args.miso) == MISO_SHA and file_hash(helper) == PIN_SHA, "Wrong workflow request or release tools")
    source, receipt, binding = source_checkpoint(args.runs_directory.resolve(strict=True), args.run, args.attempt,
                                                os.environ.get("TRUSTED_ACTOR") or "cocoa-xu")
    implementation = hashlib.sha256()
    for path in sorted([*HERE.glob("*.py"), *HERE.glob("*.sh"), HERE/"probe.rb",
                        BOTTLES/"factory_vm.py", BOTTLES/"software_common.py", BOTTLES/"carrier_stage.py",
                        BOTTLES/"run-stage.py", BOTTLES/"consume-checkpoint.py", helper]):
        implementation.update(path.name.encode() + b"\0" + bytes.fromhex(file_hash(path)))
    binding["implementationSHA256"] = implementation.hexdigest()
    for key in ("GH_TOKEN","GITHUB_TOKEN","SSH_AUTH_SOCK","MISO_ROOT_COMMAND"):
        os.environ.pop(key, None)
    profile = receipt["result"]["target"]["version"]
    require(profile in ("26.6", "26.6.1"), "Unsupported Base application profile")
    os.environ["GUEST_PASSWORD"] = upstream.read_json(BOTTLES.parents[2]/"config/miso"/profile/"image.json")["password"]
    marker = continue_once(source, request, binding, args.retry_incomplete,
                           lambda job: build(source, receipt, job, args.miso, helper))
    args.receipt_path.write_text(str(marker)+"\n")



if __name__ == "__main__":
    main()
