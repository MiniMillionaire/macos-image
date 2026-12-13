#!/usr/bin/env python3
"""Continue an accepted bootstrap workflow attempt through cold verification of stage 03."""
import argparse
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

from carrier_stage import MISO_SHA, PIN_SHA, stamp, validate_layout
from package_layer import file_hash
from software_common import json_bytes, regular_input, require

REPOSITORY = "MiniMillionaire/macos-image"
WORKFLOW = ".github/workflows/bootstrap-checkpoint.yml"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def api(path):
    return subprocess.check_output(["gh", "api", f"repos/{REPOSITORY}/{path}"])


def check_run(run, number, attempt, actor, workflow=WORKFLOW, events=("workflow_dispatch",)):
    require(run["id"] == number and run["run_attempt"] == attempt and
            run["path"] == workflow and run["event"] in events and
            run["head_branch"] == "main" and run["repository"]["full_name"] == REPOSITORY and
            run["head_repository"]["full_name"] == REPOSITORY and
            run["status"] == "completed" and run["conclusion"] == "success" and
            run["actor"]["login"] == actor == run["triggering_actor"]["login"] and
            re.fullmatch(r"[a-f0-9]{40}", run["head_sha"]), "Expected a successful trusted main workflow attempt")


def artifact_bytes(run, names, member):
    matches = []
    for candidate, name in names:
        listing = json_bytes(api(f"actions/runs/{run['id']}/artifacts?name={name}"))
        items = [i for i in listing["artifacts"] if i["name"] == name]
        require(len(items) == listing["total_count"], "Ambiguous bootstrap artifact listing")
        matches.extend((candidate, item) for item in items)
    require(len(matches) == 1, "Missing unique bootstrap artifact for this attempt")
    profile, artifact = matches[0]
    require(artifact["expired"] is False and artifact["workflow_run"]["id"] == run["id"] and
            artifact["workflow_run"]["head_sha"] == run["head_sha"] and
            0 < artifact["size_in_bytes"] < 65536, "Unexpected bootstrap artifact identity or size")
    data = api(f"actions/artifacts/{artifact['id']}/zip")
    require("sha256:"+hashlib.sha256(data).hexdigest() == artifact["digest"], "Bootstrap artifact digest differs")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        require(archive.namelist() == [member] and archive.infolist()[0].file_size < 32768,
                "Unexpected bootstrap artifact contents")
        return archive.read(member), artifact["id"], profile


def checkpoint_bytes(run, profile):
    profiles = ("26.6","26.6.1") if profile == "auto" else (profile,)
    names = [(p, f"bootstrap-{p}-{run['id']}-{run['run_attempt']}") for p in profiles]
    return artifact_bytes(run, names, "checkpoint.json")


def check_handoff(receipt, run, profile, acceptance):
    candidate = f"{run['id']}-{run['run_attempt']}"
    require(receipt["schemaVersion"] == 1 and receipt["stage"] == "base-bootstrap" and
            receipt["target"] == {"version":profile, "build":{"26.6":"25G72","26.6.1":"25G76"}[profile]} and
            receipt["run"] == candidate and receipt["workspace"] == f"runs/{candidate}/build" and
            receipt["revision"] == run["head_sha"] and receipt["misoVersion"] == "0.5.27" and
            all(receipt[k] is False for k in ("vmStarted","baseComplete","runtimeVerified")),
            "Wrong bootstrap run, target, workspace or release state")
    validate_layout(receipt["carrier"])
    expected = json_bytes(acceptance)
    require(receipt["parentAcceptanceSHA256"] == hashlib.sha256(acceptance).hexdigest() and
            receipt["parent"] == {k:expected[k] for k in ("reference","buildCandidate","acceptanceRun","acceptanceAttempt")},
            "Bootstrap belongs to a different accepted Vanilla")
    for key, path in (("journal","base/journal.json"), ("recipe","recipe.json")):
        record = receipt[key]
        require(record["path"] == path and re.fullmatch(r"[a-f0-9]{64}", record["sha256"]) and
                0 < record["bytes"], f"Unexpected {key} record")


def read_json(path):
    with regular_input(path) as stream:
        return json_bytes(stream.read())


def check_result(job, source, binding, receipt):
    require(job.resolve(strict=True) == job and file_hash(job/"bootstrap-checkpoint.json") == binding["bootstrapCheckpointSHA256"],
            "Stored output points to a different checkpoint")
    run = receipt["result"]
    completed = read_json(job/"verified-carrier.json")
    require(completed == {"carrierStamp":receipt["carrier"]["stamp"], "stageResultSHA256":receipt["stageResultSHA256"]},
            "Carrier was not finalized by the cold-verification process")
    require(read_json(job/"stage-result.json") == run and
            receipt["stageResultSHA256"] == file_hash(job/"stage-result.json") and
            run["target"] == source["target"] and run["status"] == "complete" and run["stage"] == "base-bottles" and
            run["baseComplete"] is False and run["factoryBootSession"] != run["coldBootSession"] and
            run["runtimeReceiptSHA256"] == file_hash(job/"verify-runtime.json") and
            read_json(job/"stopped.json")["Running"] is False and
            receipt["carrier"]["stamp"] == list(stamp(job/"share/workspace.sparseimage")[1:]) and
            all(receipt.get(k) == v for k, v in binding.items()), "Stored 03 receipt, carrier or source binding changed")


def write_result(path, receipt):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        json.dump(receipt, stream, indent=2)
        stream.write(chr(10))
    os.replace(stream.name, path)


def continue_once(slot, request, replay, source, binding, build):
    require(re.fullmatch(r"(?:local-)?[1-9][0-9]*-[1-9][0-9]*", request), "Invalid consumer request")
    slot.mkdir(mode=0o700, exist_ok=True)
    require(slot.resolve(strict=True) == slot, "Redirected consumer state")
    fd = os.open(slot/".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd,"r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        marker = slot/"bottle-checkpoint.json"
        if os.path.lexists(marker):
            receipt = read_json(marker)
            name = receipt["request"]
            require(re.fullmatch(r"(?:local-)?[1-9][0-9]*-[1-9][0-9]*", name), "Invalid stored consumer request")
            check_result(slot/name, source, binding, receipt)
            print("Reused verified bottles from", name)
            return
        earlier = [p for p in slot.iterdir() if p.name != ".lock"]
        finalized = [p for p in earlier if (p/"verified-carrier.json").is_file()]
        require(len(finalized) <= 1, "Multiple finalized jobs for one source")
        if finalized:
            job = finalized[0]
            require(re.fullmatch(r"(?:local-)?[1-9][0-9]*-[1-9][0-9]*", job.name), "Unexpected completed workspace")
        else:
            require(not earlier or replay, "A prior attempt is incomplete. A manual replay can retry this source.")
            job = slot/request
            job.mkdir(mode=0o700)
            build(job)
        result = read_json(job/"stage-result.json")
        receipt = dict(binding, schemaVersion=1, request=job.name,
                       workspace=f"runs/{source['run']}/bottles/{job.name}",
                       carrier={"path":"share/workspace.sparseimage","volumeUUID":source["carrier"]["volumeUUID"],
                                "bundle":"work/bottle-stage/03-bottles/bundle",
                                "stamp":list(stamp(job/"share/workspace.sparseimage")[1:])},
                       stageResultSHA256=file_hash(job/"stage-result.json"), result=result)
        check_result(job, source, binding, receipt)
        write_result(marker, receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=["auto","26.6","26.6.1"], default="auto")
    parser.add_argument("--run", type=int, required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--runs-directory", type=Path, required=True)
    parser.add_argument("--miso", type=Path, required=True)
    parser.add_argument("--ssh-pin-helper", type=Path, required=True)
    parser.add_argument("--request", required=True)
    parser.add_argument("--replay-incomplete", action="store_true")
    args = parser.parse_args()
    require(min(args.run, args.attempt) > 0, "Invalid run or attempt")
    run = json_bytes(api(f"actions/runs/{args.run}/attempts/{args.attempt}"))
    check_run(run, args.run, args.attempt, os.environ.get("TRUSTED_ACTOR") or "cocoa-xu")
    data, artifact_id, profile = checkpoint_bytes(run, args.profile)
    receipt = json_bytes(data)
    config = ROOT/"config/miso"/profile
    check_handoff(receipt, run, profile, (config/"acceptance-vanilla.json").read_bytes())
    runs = args.runs_directory.resolve(strict=True)
    build = runs/receipt["run"]/"build"
    require(build.resolve(strict=True) == build, "Redirected bootstrap workspace")
    with regular_input(build/"checkpoint.json") as retained:
        require(retained.read() == data, "Local bootstrap checkpoint differs from GitHub")
    require(file_hash(args.miso) == MISO_SHA and
            file_hash(args.ssh_pin_helper) == PIN_SHA, "Wrong released MISO or public-key inspection helper")
    binding = {"bootstrapArtifactID":artifact_id, "bootstrapCheckpointSHA256":hashlib.sha256(data).hexdigest(),
               "sourceRun":receipt["run"], "sourceRevision":receipt["revision"], "parent":receipt["parent"],
               "recipe":receipt["recipe"], "journal":receipt["journal"], "misoSHA256":MISO_SHA, "pinHelperSHA256":PIN_SHA}
    def construct(job):
        env = {k:v for k,v in os.environ.items() if k not in {"GH_TOKEN","GITHUB_TOKEN","SSH_AUTH_SOCK","MISO_ROOT_COMMAND"}}
        env["GUEST_PASSWORD"] = json_bytes((config/"image.json").read_bytes())["password"]
        verified = job/"bootstrap-checkpoint.json"
        verified.write_bytes(data)
        subprocess.run([sys.executable, "-B", HERE/"carrier_stage.py", build, job, verified, args.miso, args.ssh_pin_helper],
                       env=env, check=True)
    continue_once(build.parent/"bottles", args.request, args.replay_incomplete, receipt, binding, construct)


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        sys.exit(str(error))
