import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid

from source import HERE, PROFILE, apps
from guest import verified_migration
from certificates import effective_inputs
from carrier_stage import PIN_SHA, stamp
from factory_inputs import rooted
from factory_vm import boot_stage, command
from package_layer import file_hash
from software_common import require

ROOT = HERE.parents[2]
STAGES = ("security", "settings", "certificates", "cleanup")


def implementation(revision=None):
    sha = hashlib.sha256()
    tools = [ROOT / p for p in ("ci/remove-inherited-screen-policy.sh", "ci/stock-policy-migration.py",
                                "ci/acceptance/stock-privacy.py", "ci/acceptance/helpers/time-machine-state.py", "ci/checkpoint-builder.sh", "ci/shrink-isolated-image.sh")]
    for path in sorted((*HERE.glob("*.py"), HERE / "guest-stage.sh", apps.BOTTLES / "factory_vm.py", *tools)):
        if revision is None:
            digest = bytes.fromhex(file_hash(path))
        else:
            content = subprocess.check_output(["git", "-C", ROOT, "show", f"{revision}:{path.relative_to(ROOT)}"])
            digest = hashlib.sha256(content).digest()
        sha.update(path.name.encode() + b"\0" + digest)
    return sha.hexdigest()


def retained_implementation(result):
    active = implementation()
    if result["implementationSHA256"] == active:
        return True
    approved = apps.upstream.read_json(HERE / "reviewed-predecessor.json")
    if (result["revision"], result["implementationSHA256"], active) != (
            approved["revision"], approved["implementationSHA256"], approved["compatibleImplementationSHA256"]):
        return False
    revision = approved["revision"]
    return (subprocess.run(["git", "-C", ROOT, "merge-base", "--is-ancestor", revision, "HEAD"]).returncode == 0 and
            implementation(revision) == result["implementationSHA256"])


def verify(evidence, prepared):
    session = str(uuid.UUID((evidence / "boot-session").read_text().strip()))
    stages = {}
    prior = None
    for stage in STAGES:
        path = rooted(evidence, stage + ".json")
        report = apps.upstream.read_json(path)
        require(report["stage"] == stage and report["target"] == prepared["target"] and
                report["bootSession"] == session, "Final stage target or boot differs")
        if stage == "security":
            require(report["baseSecurityProfile"] == PROFILE and report["sipEnabled"] is True and
                    report["authenticatedRootEnabled"] is True and report["screenRecordingPregrantApplied"] is False and
                    report["timeMachineAutoBackup"] is False and
                    report["sourceApplicationCheckpointSHA256"] == prepared["source"]["applicationCheckpointSHA256"],
                    "Stock guest security evidence differs")
        else:
            require(report["priorStageSHA256"] == prior, "Final stage evidence order differs")
        prior = stages[stage] = file_hash(path)
    return session, stages


def checked_final(slot, marker, identity, miso, toolsha):
    record = apps.upstream.read_json(marker)
    require(re.fullmatch(r"(?:local-)?[1-9][0-9]*-[1-9][0-9]*",record["request"]) and
            record["source"] == identity and record["result"]["source"] == identity and
            record["result"]["misoSHA256"] == toolsha == file_hash(miso) and
            retained_implementation(record["result"]), "Retained final candidate differs")
    job = rooted(slot, record["request"])
    evidence = rooted(job, "evidence")
    report = apps.upstream.read_json(rooted(evidence, "publication.json"))
    require(report["constructionSHA256"] == file_hash(rooted(evidence, "construction.json")) and
            record["publicationSHA256"] == file_hash(rooted(evidence, "publication.json")) and
            apps.upstream.read_json(rooted(evidence,"construction.json")) == record["result"] and
            record["result"]["finalStopped"] is True and record["result"]["vmStarted"] is True and
            report["baseSecurityProfile"] == PROFILE and report["runtimeVerified"] is False and
            file_hash(rooted(evidence,"application-checkpoint.json")) == identity["applicationCheckpointSHA256"],
            "Retained construction evidence differs")
    require(file_hash(rooted(evidence, "certificate-inputs.json")) == record["result"]["certificateInputsSHA256"],
            "Retained certificate input evidence changed")
    image = rooted(job, "tart/vms/base")
    require(set(record["files"]) == {"disk.img","nvram.bin","config.json"} and
            all(list(stamp(rooted(image, key))[1:]) == value for key, value in record["files"].items()) and
            all(file_hash(rooted(evidence, stage+".json")) == record["result"]["stages"][stage] for stage in STAGES),
            "Retained final disk or a stage receipt changed")
    command("/bin/bash",ROOT / "ci/shrink-image.sh","--check",image,evidence / "disk-shrink.json")


def migrate_policy(job, prepared):
    image = rooted(job, "tart/vms/base")
    migration_root = job / "policy-migration"
    marker = job / "policy-complete.json"
    if not marker.exists():
        for name, expected in prepared["files"].items():
            require(file_hash(rooted(image, name)) == expected, "Stopped source preparation changed")
        command("/bin/bash", ROOT / "ci/remove-inherited-screen-policy.sh", prepared["target"]["version"], image, migration_root)
        migration = rooted(migration_root, "screen-policy-migration.json")
        require(verified_migration(apps.upstream.read_json(migration), prepared["target"]), "Missing verified project policy removal")
        shutil.copyfile(migration, job / "evidence/screen-policy-migration.json")
        apps.upstream.write_result(marker, {"source":prepared["source"],"sha256":file_hash(migration),
                                   "files":{k:list(stamp(rooted(image,k))[1:]) for k in prepared["files"]}})
    saved = apps.upstream.read_json(marker)
    migration = rooted(job, "evidence/screen-policy-migration.json")
    require(saved["source"] == prepared["source"] and saved["sha256"] == file_hash(migration) and
            verified_migration(apps.upstream.read_json(migration), prepared["target"]) and
            all(list(stamp(rooted(image, k))[1:]) == saved["files"][k] for k in prepared["files"]),
            "Stopped policy or guest disk changed before boot")
    return migration


def run_guest(job, prepared, app, miso, toolsha):
    require(file_hash(miso) == toolsha, "Unexpected finalizer MISO binary")
    pin = apps.BOTTLES / "guest-public-key.py"
    require(file_hash(pin) == PIN_SHA, "Unexpected SSH identity helper")
    work = job / "tart"
    image = work / "vms/base"
    evidence = job / "evidence"
    revision = subprocess.check_output(["git","-C",ROOT,"rev-parse","HEAD"],text=True).strip()
    require(re.fullmatch(r"[a-f0-9]{40}", revision), "Missing construction revision")
    migration = migrate_policy(job, prepared)
    shared = job / "guest-inputs"
    shared.mkdir()
    shutil.copytree(job / "inputs", shared / "inputs")
    for name in ("guest-stage.sh", "guest.py"):
        shutil.copyfile(HERE / name, shared / name)
    shutil.copyfile(ROOT / "ci/acceptance/helpers/time-machine-state.py", shared / "time-machine-state.py")
    shutil.copyfile(miso, shared / "miso")
    (shared / "miso.sha256").write_text(toolsha + "\n")
    shutil.copyfile(migration, shared / "screen-policy-migration.json")
    ca, ca_inputs = effective_inputs(shared / "inputs", evidence, prepared, image / "disk.img",
                                     apps.upstream.read_json(migration)["dataVolumeUUID"])
    shutil.copyfile(evidence / "certificate-inputs.json", shared / "certificate-inputs.json")
    apps.upstream.write_result(shared / "binding.json", dict(prepared, plans=dict(prepared["plans"],certificates=ca),
                               inheritedPolicyMigrationSHA256=file_hash(migration),
                               certificateInputsSHA256=file_hash(evidence / "certificate-inputs.json"),
                               effectiveRecipeSHA256=ca_inputs["effectiveRecipeSHA256"]))
    config = apps.upstream.read_json(ROOT / "config/miso" / prepared["target"]["version"] / "image.json")
    env = dict(os.environ, TART_HOME=str(work), TART_NO_AUTO_PRUNE="1", GUEST_PASSWORD=config["password"])
    tart = shutil.which("tart")
    require(tart, "Missing Tart")
    command(tart, "set", "base", "--random-mac", env=env, stdout=subprocess.DEVNULL)
    boot_stage(tart, env, "base", image / "disk.img", pin, shared, job / "guest", "finalize",
               self_shutdown=True, files=["boot-session", *(s + ".json" for s in STAGES)])
    session, stages = verify(job / "guest", prepared)
    require(session not in (app["result"]["factoryBootSession"], app["result"]["coldBootSession"]),
            "Finalization reused an earlier boot")
    security = apps.upstream.read_json(rooted(job / "guest", "security.json"))
    require(security["inheritedPolicyMigrationSHA256"] == file_hash(migration), "Stock policy migration evidence changed")
    for stage in STAGES:
        shutil.copyfile(job / "guest" / (stage + ".json"), evidence / (stage + ".json"))
    proof = {"schemaVersion":1,"stage":"base-final","variant":"base","target":prepared["target"],
             "baseSecurityProfile":PROFILE,"vmStarted":True,"source":prepared["source"],"stages":stages,
             "bootSession":session,"finalStopped":True,"misoSHA256":toolsha,"revision":revision,
             "implementationSHA256":implementation(), "inheritedPolicyMigrationSHA256":file_hash(migration),
             "certificateInputsSHA256":file_hash(evidence / "certificate-inputs.json")}
    apps.upstream.write_result(evidence / "construction.json", proof)
    before = {name:list(stamp(image / name)[1:]) for name in prepared["files"]}
    apps.upstream.write_result(job / "guest-complete.json", {"source":prepared["source"],"stoppedFiles":before,
                               "constructionSHA256":file_hash(evidence / "construction.json")})


def complete(job, slot, prepared, app, miso, toolsha, through_guest=False):
    require(file_hash(miso) == toolsha, "Unexpected finalizer MISO binary")
    evidence = job / "evidence"
    image = rooted(job, "tart/vms/base")
    guest_marker = job / "guest-complete.json"
    if not guest_marker.exists():
        run_guest(job, prepared, app, miso, toolsha)
    saved = apps.upstream.read_json(guest_marker)
    proof = apps.upstream.read_json(rooted(evidence, "construction.json"))
    session, stages = verify(rooted(job,"guest"), prepared)
    require(saved["source"] == proof["source"] == prepared["source"] and proof["misoSHA256"] == toolsha and
            saved["constructionSHA256"] == file_hash(rooted(evidence,"construction.json")) and
            proof["bootSession"] == session and proof["stages"] == stages and proof["vmStarted"] is True and
            proof["finalStopped"] is True and proof["baseSecurityProfile"] == PROFILE, "Unverified stopped guest")
    for stage in STAGES:
        require(file_hash(rooted(evidence,stage+".json")) == stages[stage], "Stopped guest evidence changed")
    shrink = evidence / "disk-shrink.json"
    if not shrink.exists():
        require(all(list(stamp(rooted(image, k))[1:]) == saved["stoppedFiles"][k] for k in prepared["files"]),
                "Final guest disk changed before shrink")
        if through_guest:
            return guest_marker
        command("/bin/bash", ROOT / "ci/shrink-isolated-image.sh", prepared["target"]["version"], image, shrink)
    command("/bin/bash", ROOT / "ci/shrink-image.sh", "--check", image, shrink)
    revision = proof["revision"]
    profile = prepared["target"]["version"]
    config_file = ROOT / "config/miso" / profile / "profile.json"
    publication = json.loads(subprocess.check_output(["/bin/bash","-c",'source "$1"; offline_publication "$2"',
                                                     "finalizer",ROOT / "ci/offline-profile.sh",config_file]))
    result = {"target":prepared["target"], "profile":profile,"publication":publication,"variant":"base",
              "revision":revision,"vmStarted":True,"runtimeVerified":False,"baseSecurityProfile":PROFILE,
              "constructionSHA256":file_hash(evidence / "construction.json"),
              "diskShrink":apps.upstream.read_json(evidence / "disk-shrink.json"),
              "componentInstallation":None,"xcodeVersion":"","xcodeFlavor":"full"}
    apps.upstream.write_result(evidence / "publication.json", result)
    marker = slot / "final-base.json"
    apps.upstream.write_result(marker, {"request":job.name,"source":prepared["source"],"result":proof,
                                        "publicationSHA256":file_hash(evidence / "publication.json"),
                                        "files":{name:list(stamp(image / name)[1:]) for name in prepared["files"]}})
    return marker
