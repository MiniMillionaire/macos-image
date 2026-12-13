import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tarfile

from approve_source import checked_json
from factory_vm import command
from package_layer import file_hash
from software_common import digest, regular_input, require, safe_rel
from source_inventory import PREFIX


def save(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")


def rooted(root, name):
    require(safe_rel(name), "Unsafe recipe input path")
    path = root / name
    require(path.resolve() == path, "Recipe input path contains a symlink")
    return path


def copy_pinned(source, target, sha):
    target.parent.mkdir(parents=True, exist_ok=True)
    with regular_input(source) as stream:
        if os.fstat(stream.fileno()).st_dev == target.parent.stat().st_dev:
            command("/bin/cp", "-cP", source, target)
        else:
            with target.open("xb") as snapshot:
                shutil.copyfileobj(stream, snapshot)
    require(file_hash(target) == sha and not os.path.samefile(source, target), "Input snapshot mismatch")


def fixture_policy(selection, archives):
    fixtures, links = [], []
    templates = {"cmake": "share/cmake/Templates/Windows/Windows_TemporaryKey.pfx",
                 "node": "lib/node_modules/npm/.npmrc"}
    for item in selection["payloads"]:
        formula = item["formula"]
        name = formula["name"]
        key = name.split("@")[0]
        if key not in templates:
            continue
        version = formula["version"] + ("_" + str(formula["revision"]) if formula["revision"] else "")
        member = f"{name}/{version}/{templates[key]}"
        destination = PREFIX + "/Cellar/" + member
        archive = item["archive"]
        require(archive["path"] == name + ".tar.gz", "Invalid bottle archive name")
        with regular_input(archives / archive["path"]) as stream:
            require(digest(stream) == archive["sha256"], "Invalid public bottle source")
            stream.seek(0)
            with tarfile.open(fileobj=stream, mode="r|gz") as tar:
                for entry in tar:
                    if entry.name != member:
                        continue
                    require(entry.isreg() and not entry.pax_headers, "Unexpected public fixture type or metadata")
                    with tar.extractfile(entry) as content:
                        sha = digest(content)
                    fixtures.append({"formula":name, "member":member, "kind":"file", "archiveSHA256":archive["sha256"],
                                     "pathSHA256":hashlib.sha256(destination.encode()).hexdigest(), "sha256":sha,
                                     "bytes":entry.size, "mode":entry.mode, "mtime":entry.mtime})
                    if key == "node":
                        path = PREFIX + "/" + templates[key]
                        links.append({"path":path, "pathSHA256":hashlib.sha256(path.encode()).hexdigest(),
                                      "memberPathSHA256":fixtures[-1]["pathSHA256"],
                                      "witnesses":["LICENSE","README.md","index.js","npmrc","package.json"]})
    return fixtures, links


def prepare(args, shared, input_root, work):
    recipe = checked_json(args.recipe, args.recipe_sha256)
    target = recipe["target"]
    require((target["version"], target["build"]) in {("26.6", "25G72"), ("26.6.1", "25G76")},
            "No Tahoe bottle factory route for target")
    steps = [s for s in recipe["steps"] if s["stage"] == "bottles"]
    require(len(steps) == 1, "Missing unique Base bottles stage")
    step = steps[0]
    resolution_ref = step["files"]["resolution"]
    resolution_path = rooted(input_root, resolution_ref["path"])
    source_bottles = rooted(input_root, step["directories"]["bottles"])
    resolution = checked_json(resolution_path, resolution_ref["sha256"])
    roots = step["formulae"]
    require(roots and all(re.fullmatch(r"[a-z0-9+@._-]+", name) for name in roots) and len(set(roots)) == len(roots),
            "Invalid recipe bottle roots")
    selection_args = [arg for name in roots for arg in ("--formula", name)]
    shared.mkdir()
    selection_file = shared / "selection.json"
    with selection_file.open("xb") as stream:
        command(args.miso, "base", "bottles", "verify", "--resolution", resolution_path.parent,
                "--bottles", source_bottles, *selection_args, stdout=stream)
    selection_sha = file_hash(selection_file)
    selection = checked_json(selection_file, selection_sha)
    target = recipe["target"]
    require(selection["target"] == resolution["target"] == target and
            selection["resolutionSHA256"] == resolution_ref["sha256"] and selection.get("xcode") is None,
            "Selected bottles belong to a different recipe")
    tools = Path(__file__).resolve().parent
    for name in ("guest-stage.sh", "postinstall.py"):
        shutil.copyfile(tools / name, shared / name)
    copy_pinned(args.miso, shared / "miso", args.miso_sha256)
    local_resolution = shared / "resolution/resolution.json"
    copy_pinned(resolution_path, local_resolution, resolution_ref["sha256"])
    for entry in resolution["metadata"]:
        require(entry["path"].startswith("metadata/"), "Invalid resolution metadata location")
        copy_pinned(rooted(resolution_path.parent, entry["path"]), shared / "resolution" / entry["path"], entry["sha256"])
    for item in selection["payloads"]:
        name = item["formula"]["name"]
        require(re.fullmatch(r"[a-z0-9+@._-]+", name), "Invalid selected formula name")
        for key, filename in (("archive", name+".tar.gz"), ("index", name+".tar.index.json")):
            entry = item[key]
            require(entry["path"] == filename, "Invalid selected bottle location")
            copy_pinned(rooted(source_bottles, filename), shared / "bottles" / filename, entry["sha256"])
    for name, text in (("roots","\n".join(roots)),("version",target["version"]),("build",target["build"]),
                       ("selection.sha256",selection_sha),("miso.sha256",args.miso_sha256)):
        (shared / name).write_text(text + "\n")
    descriptor = {"command":["base","bottles","install-guest"],"misoSHA256":args.miso_sha256,"formulae":roots,
                  "selectionSHA256":selection_sha, "scriptSHA256":file_hash(shared/"guest-stage.sh"),
                  "probesSHA256":file_hash(shared/"postinstall.py")}
    save(work / "factory-command.json", descriptor)
    return recipe, selection, resolution_path, source_bottles, selection_args


def create_policy(args, work, shared, recipe, selection, disk_sha):
    fixtures, links = fixture_policy(selection, shared/"bottles")
    sources = json.loads((Path(__file__).resolve().parents[3]/"config/miso/homebrew-sources.json").read_bytes())
    repo = sources["repositories"]["Homebrew/homebrew-core"]
    require(re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", repo), "Invalid public core repository")
    return {"target":recipe["target"], "formulaRoots":len((shared/"roots").read_text().splitlines()),
            "bottleCount":len(selection["payloads"]), "approvedPublicTaps":["https://github.com/"+repo+".git"],
            "verifiedBottleFixtures":fixtures, "verifiedPrefixLinks":links,
            "postInstall":[item["formula"]["name"] for item in selection["payloads"] if item["formula"]["hasPostInstall"]],
            "inputs":{"recipe":str(args.recipe),"selection":str(shared/"selection.json"),"resolution":str(shared/"resolution/resolution.json"),
                      "bootstrapInventory":str(args.bootstrap_inventory),"bottles":str(shared/"bottles")},
            "pins":{"recipe":args.recipe_sha256,"selection":file_hash(shared/"selection.json"),
                    "resolution":selection["resolutionSHA256"],"bootstrapInventory":args.bootstrap_inventory_sha256,
                    "bootstrapDisk":disk_sha,"source02Manifest":args.source_02_sha256,"installer":file_hash(work/"factory-command.json"),
                    "miso":args.miso_sha256}}
