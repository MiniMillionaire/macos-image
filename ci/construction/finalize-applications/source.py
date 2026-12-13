import hashlib
import importlib.util
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("application_checkpoint", HERE.parent / "guest-software/consume.py")
apps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(apps)

from carrier_stage import stamp
from factory_inputs import rooted
from package_layer import file_hash
from software_common import json_bytes, regular_input, require

PROFILE = "stock-protections-no-screen-recording"
TARGETS = {"26.6": "25G72", "26.6.1": "25G76"}


def source(runs, run, attempt, actor):
    api = apps.upstream
    info = json_bytes(api.api(f"actions/runs/{run}/attempts/{attempt}"))
    api.check_run(info, run, attempt, actor, ".github/workflows/application-checkpoint.yml",
                  ("workflow_run", "workflow_dispatch"))
    name = f"applications-{run}-{attempt}"
    data, artifact, _ = api.artifact_bytes(info, [(name, name)], "application-checkpoint.json")
    app = json_bytes(data)
    bottle_key = app["source"]["sourceRun"]
    require(re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*", bottle_key), "Invalid bottle workflow identity")
    num, att = map(int, bottle_key.split("-"))
    bottle_dir, bottle, binding = apps.source_checkpoint(runs, num, att, actor)
    require(all(app["source"][key] == value for key, value in binding.items()), "Wrong registered bottle source")
    request = app["request"]
    require(re.fullmatch(r"(?:local-)?[1-9][0-9]*-[1-9][0-9]*", request), "Invalid application workspace")
    slot = rooted(bottle_dir, "applications")
    with regular_input(rooted(slot, "application-checkpoint.json")) as stream:
        require(stream.read() == data, "Registered application receipt differs from local marker")
    job = rooted(slot, request)
    result = app["result"]
    target = result["target"]
    require(app["schemaVersion"] == 1 and result["stage"] == "base-applications" and result["baseComplete"] is False and
            result["stoppedFactory"] == "application-factory/vms/factory" and target == bottle["result"]["target"] and
            TARGETS.get(target["version"]) == target["build"] and
            result["source03ManifestSHA256"] == bottle["result"]["stopped03ManifestSHA256"] and
            result["recipeSHA256"] == bottle["recipe"]["sha256"], "Unexpected application checkpoint")
    media = rooted(job, "share/workspace.sparseimage")
    require(list(stamp(media)[1:]) == result["carrierStamp"], "Stopped application carrier changed")
    for phase in ("factory", "cold"):
        state = api.read_json(rooted(job, phase + "/stopped.json"))
        require(state["State"] == "stopped" and state["Running"] is False, "Application guest was not stopped")
    require(file_hash(rooted(job, "cold/runtime.json")) == result["coldRuntimeSHA256"] and
            all(file_hash(rooted(job, "factory/" + s + ".json")) == result["stages"][s] for s in apps.STAGES),
            "Application evidence changed")
    identity = dict(applicationRun=f"{run}-{attempt}", applicationArtifactID=artifact,
                    applicationCheckpointSHA256=hashlib.sha256(data).hexdigest(), bottleRun=bottle_key,
                    source03ManifestSHA256=result["source03ManifestSHA256"], recipeSHA256=result["recipeSHA256"])
    return job, bottle, app, identity, data
