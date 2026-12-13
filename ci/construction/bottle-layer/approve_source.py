#!/usr/bin/env python3
"""Approve ordinary application files from one authenticated, stopped Base bottle factory."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from bottle_fixtures import export_fixtures, verified_fixtures
from software_common import digest, entries, json_bytes, regular_input, require
from software_volume import Volume, ownership_enabled, qualify_trust, validate_receipts
from source_inventory import (CONFIGS, PREFIX, TRUST, check_bootstrap, check_tree,
                              link_semantics, read_rows, valid_sha, verify_root_changes)


def checked_json(path, expected):
    require(valid_sha(expected), "Invalid evidence digest")
    with regular_input(path) as stream:
        data = stream.read()
    require(hashlib.sha256(data).hexdigest() == expected, "Evidence digest mismatch for " + path.name)
    return json_bytes(data)


def restricted_roots(counts):
    roots = counts["restrictedRootHashes"]
    require(isinstance(roots, list) and counts["restrictedRoots"] == len(roots), "Incomplete restricted-node counts")
    result = set()
    for entry in roots:
        require(set(entry) == {"pathSHA256", "kind"} and valid_sha(entry["pathSHA256"]) and
                entry["kind"] in {"file", "directory", "symlink"}, "Invalid restricted-node evidence")
        result.add((entry["pathSHA256"], entry["kind"]))
    require(len(result) == len(roots), "Duplicate restricted-node evidence")
    return result


class Rejected(ValueError):
    def __init__(self, message, items):
        super().__init__(message)
        self.items = items


def check_exclusions(before, after, declared, selection, prefix_links=()):
    archives = {item["formula"]["name"]: item["archive"]["sha256"] for item in selection["payloads"]}
    known = set()
    for item in declared:
        require(set(item) == {"pathSHA256", "kind", "formula", "archiveSHA256", "member", "bytes", "sha256", "mode", "mtime"} and
                valid_sha(item["pathSHA256"]) and item["kind"] in {"file", "directory", "symlink"} and
                item["formula"] in archives and archives[item["formula"]] == item["archiveSHA256"],
                "Excluded vendor member is not bound to its selected bottle")
        known.add((item["pathSHA256"], item["kind"]))
    require(len(known) == len(declared), "Duplicate vendor exclusions")
    originals = {entry["pathSHA256"] for entry in declared}
    for link in prefix_links:
        require(set(link) == {"path", "pathSHA256", "memberPathSHA256", "witnesses"} and
                link["memberPathSHA256"] in originals and hashlib.sha256(link["path"].encode()).hexdigest() == link["pathSHA256"] and
                (link["pathSHA256"], "symlink") not in known, "Unbound or duplicate prefix link")
        known.add((link["pathSHA256"], "symlink"))
    additions, removals = after - before - known, before - after
    if additions or removals:
        changes = [{"change": change, "pathSHA256": h, "kind": k}
                   for change, group in (("added", additions), ("removed", removals)) for h, k in sorted(group)]
        raise Rejected("Unexpected restricted paths in application data", changes)


def check_pins(proof, policy, selection, recipe):
    require(proof["kind"] in {"application-software-factory", "private-clean-application-software-factory"} and proof["stage"] == "base-bottles"
            and proof["phase"] == "03-bottles" and proof["target"] == recipe["target"] == selection["target"] == policy["target"]
            and proof["guestExit"] == 0 and proof["factoryStopped"] is True and proof["originalSourceUnchanged"] is True
            and proof["guestOwnershipEnabled"] is True and proof["formalBaseComplete"] is False,
            "Factory provenance, stopped state or target differs")
    pins = policy["pins"]
    bindings = {"source02ManifestSHA256": "source02Manifest", "bootstrapDiskSHA256": "bootstrapDisk",
                "factoryCommandSHA256": "installer", "selectionSHA256": "selection",
                "resolutionSHA256": "resolution", "recipeSHA256": "recipe"}
    require(all(valid_sha(pins[p]) and proof[k] == pins[p] for k, p in bindings.items()), "Factory input pins differ")
    require(proof["pins"]["miso"] == pins["miso"], "Factory executable differs")
    stage = recipe["steps"][2]
    require(stage["stage"] == "bottles" and stage["files"]["resolution"]["sha256"] ==
            selection["resolutionSHA256"] == pins["resolution"] and proof["roots"] == stage["formulae"] and
            len(set(proof["roots"])) == policy["formulaRoots"], "Unbound recipe roots")
    versions = {}
    for item in selection["payloads"]:
        f = item["formula"]
        require(re.fullmatch(r"[a-z0-9+@._-]+", f["name"]) and f["name"] not in versions and
                item["archive"]["sha256"] == f["bottle"]["sha256"], "Invalid preverified bottle selection")
        versions[f["name"]] = f["version"] + ("_" + str(f["revision"]) if f["revision"] else "")
    require(len(versions) == proof["installed"] == policy["bottleCount"] and set(proof["roots"]) <= versions.keys(),
            "Invalid selected software count")
    scripts = {item["formula"]["name"] for item in selection["payloads"] if item["formula"]["hasPostInstall"]}
    require(set(proof["postInstall"]) == scripts, "Postinstall probes differ from the selected formulae")
    return versions


def check_post(runtime, bottles, versions, proof, policy):
    require({"version": runtime["version"], "build": runtime["build"]} == bottles["target"] == proof["target"] and
            bottles["verified"] == len(versions) and runtime["actual"] == bottles["actual"] == versions and
            runtime["missing"] == bottles["missing"] == "" and runtime["baseComplete"] is False and
            bottles["formalBaseComplete"] is False, "Native package version or dependency mismatch")
    checks = runtime["postInstall"]
    require(set(checks) == set(proof["postInstall"]) == set(policy["postInstall"]), "Incomplete postinstall evidence")
    require(checks["ca-certificates"]["validatedPublicCertificates"] > 0 and
            checks["openssl@4"]["certificateLink"] == "/opt/homebrew/etc/ca-certificates/cert.pem" and
            checks["python@3.15"]["venvTest"] is True and checks["python@3.15"]["writableVenvScriptEntries"] > 0 and
            checks["gcc"]["compiledAndExecuted"] is True and checks["gcc"]["postInstallOnDarwin"] == "no-op",
            "Software postinstall verification failed")
    return checks


def plan(before, after, fixtures):
    for key in sorted(before.keys() | after.keys() | fixtures.keys()):
        if key in fixtures:
            yield fixtures[key]
        elif key in CONFIGS:
            yield {"op": "keep-baseline", "path": key, "nativeMetadata": before[key]}
        elif key not in after:
            yield {"op": "remove", "path": key, "before": before[key]}
        elif before.get(key) == after[key]:
            yield {"op": "keep-baseline", "path": key, "nativeMetadata": after[key]}
        else:
            yield {"op": "upsert", "path": key, "nativeMetadata": after[key]}


def source_files(volume, after, selection, versions, policy):
    receipts = validate_receipts(volume, selection, versions)
    trust = qualify_trust(volume, set(policy["approvedPublicTaps"]))
    fixed = set(CONFIGS) | {TRUST + "/trust.json", PREFIX + "/etc/ca-certificates/cert.pem"}
    fixed.update(PREFIX + "/Cellar/" + name + "/" + version + "/INSTALL_RECEIPT.json" for name, version in versions.items())
    for key in fixed:
        require(after[key]["kind"] == "file", "Fixed product path is not a file")
        with volume.regular(key) as fp:
            require(digest(fp) == after[key]["sha256"], "Stopped source differs from authenticated native inventory")
    link = PREFIX + "/etc/openssl@4/cert.pem"
    require(after[link]["kind"] == "symlink" and after[link]["link"] == "/opt/homebrew/etc/ca-certificates/cert.pem",
            "Unexpected native OpenSSL link")
    with volume.directory(PREFIX + "/etc/openssl@4") as fd:
        require(os.readlink("cert.pem", dir_fd=fd) == after[link]["link"], "Stopped OpenSSL link differs")
    return receipts, trust


def qualify(policy_path, policy_sha, receipt_path, receipt_sha, source_data, output):
    policy = checked_json(policy_path, policy_sha)
    pins = policy["pins"]
    proof = checked_json(receipt_path, receipt_sha)
    inputs = {}
    for name in ("recipe", "resolution", "selection", "bootstrapInventory"):
        inputs[name] = checked_json(policy_path.parent / policy["inputs"][name], pins[name])
    versions = check_pins(proof, policy, inputs["selection"], inputs["recipe"])
    require(inputs["resolution"]["target"] == proof["target"] and
            {x["name"] for x in inputs["resolution"]["requests"]} == set(proof["roots"]), "Resolution roots differ")
    files = proof["artifacts"]
    control = receipt_path.parent / "control"
    fixed = {"before.jsonl.gz", "after.jsonl.gz", "before-counts.json", "after-counts.json", "bottle-result.json", "runtime.json"}
    require(all(proof["evidence"]["control/" + k] == files[k] and valid_sha(files[k]) for k in fixed),
            "Source receipt does not bind all artifacts")
    before = read_rows(control / "before.jsonl.gz", files["before.jsonl.gz"])
    after = read_rows(control / "after.jsonl.gz", files["after.jsonl.gz"])
    baseline = entries(inputs["bootstrapInventory"])
    groups = {"before": check_tree(before), "after": check_tree(after)}
    check_bootstrap(before, baseline)
    before_counts, after_counts, bottles, runtime = [
        checked_json(control / k, files[k]) for k in ("before-counts.json", "after-counts.json", "bottle-result.json", "runtime.json")]
    require(before_counts["entries"] == len(before) and after_counts["entries"] == len(after), "Invalid native counts")
    hidden_before = restricted_roots(before_counts)
    hidden_after = restricted_roots(after_counts)
    check_exclusions(hidden_before, hidden_after, policy["verifiedBottleFixtures"], inputs["selection"], policy["verifiedPrefixLinks"])
    changes = verify_root_changes(before, after)
    checks = check_post(runtime, bottles, versions, proof, policy)
    volume = Volume(source_data)
    try:
        require(ownership_enabled(volume.path), "The stopped source must be mounted read-only with owners enabled")
        recovered, trust = source_files(volume, after, inputs["selection"], versions, policy)
        fixtures, contents = verified_fixtures(policy_path.parent / policy["inputs"]["bottles"], policy["verifiedBottleFixtures"],
                                              policy["verifiedPrefixLinks"], inputs["selection"], hidden_after - hidden_before, volume, after)
    finally:
        os.close(volume.fd)
    semantics = link_semantics(after)
    plan_file = output / "approved-paths.jsonl.gz"
    with tempfile.TemporaryDirectory(dir=output) as staging:
        temporary = Path(staging) / "plan"
        with temporary.open("xb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=3, mtime=0) as stream:
            for entry in plan(before, after, fixtures):
                stream.write((json.dumps(entry, separators=(",", ":"), sort_keys=True) + "\n").encode())
        with temporary.open("rb") as stream:
            plan_sha = digest(stream)
        fixture_file = Path(staging) / "upstream-fixtures.json"
        fixture_file.write_text(json.dumps(list(fixtures.values()), indent=2, sort_keys=True) + "\n")
        export_fixtures(Path(staging) / "verified-bottle-files", contents)
        os.replace(Path(staging) / "verified-bottle-files", output / "verified-bottle-files")
        os.replace(fixture_file, output / "upstream-fixtures.json")
        os.replace(temporary, plan_file)
    return {"scope":"ordinary-software-only","qualification":"approved-source","stage":"03-bottles","target":proof["target"],
            "sourceReceiptSHA256":receipt_sha,"policySHA256":policy_sha,
            "beforeSHA256":files["before.jsonl.gz"],"afterSHA256":files["after.jsonl.gz"],"approvedPathsSHA256":plan_sha,
            "restrictedRootsKept":sorted(hidden_before),"verifiedBottleFixtures":list(fixtures.values()),
            "baselineGitConfigs":[{"path":p,"baselineSHA256":before[p]["sha256"],"factorySHA256":after[p]["sha256"]}
                                  for p in sorted(CONFIGS)],
            "formulaRoots":len(proof["roots"]),"verifiedReceipts":len(recovered),"postInstall":checks,"trust":trust,
            "hardlinkGroups":groups,"nativeDelta":changes,"linkSemantics":semantics,
            "postTransferManifestMatched":False,"runtimeAcceptance":False}
