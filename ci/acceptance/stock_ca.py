import copy
import json
from pathlib import Path
import re
import subprocess
import sys

from helpers import stock_trust as trust

APPLE_PATHS = {"System/Library/Keychains/SystemRootCertificates.keychain", "System/Library/Keychains/SystemTrustSettings.plist"}


def require(value, message):
    if not value:
        raise ValueError(message)


def contents(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024**2, f"Invalid {path.name}")
    return path.read_bytes()


def load(path, expected=None):
    data = contents(path)
    if expected is not None:
        require(trust.digest(data) == expected, f"Changed {path.name}")
    return json.loads(data)


def item(path, name):
    data = contents(path)
    return {"path": name, "bytes": len(data), "sha256": trust.digest(data)}


def plan_record(recipe):
    step, = [s for s in recipe["steps"] if s["stage"] == "certificates"]
    return step["files"]["plan"]


def profile_pins(config):
    return {"profileSnapshotSHA256": trust.digest(contents(config / "trust-snapshot.json")),
            "profileClassificationSHA256": trust.digest(contents(config / "trust-classification.json"))}


def validate_inputs(directory, config, construction):
    target = construction["target"]
    binding = load(directory / "certificate-inputs.json", construction["certificateInputsSHA256"])
    source_sha = construction["source"]["recipeSHA256"]
    require(binding["schemaVersion"] == 1 and binding["target"] == target and
            binding["originalRecipeSHA256"] == source_sha and binding["detachedSnapshotVerified"] is True,
            "Incorrect certificate input lineage")
    snapshot_path = config / "trust-snapshot.json"
    class_path = config / "trust-classification.json"
    snapshot = load(snapshot_path, binding["profileSnapshotSHA256"])
    official = load(class_path, binding["profileClassificationSHA256"])
    target_keys = {"product_version": target["version"], "product_build": target["build"]}
    require(snapshot["target"] == official["target"] == target_keys, "Certificate target differs")
    original = load(directory / "original-recipe.json", source_sha)
    effective = load(directory / "effective-recipe.json", binding["effectiveRecipeSHA256"])
    expected_recipe = copy.deepcopy(original)
    for prefix, recipe in (("original", original), ("effective", effective)):
        path = directory / (prefix + "-certificates-plan.json")
        require(plan_record(recipe) == item(path, "plans/certificates.json"), "Recipe certificate record differs")
    plan_record(expected_recipe).update(plan_record(effective))
    require(original["target"] == effective["target"] == target and expected_recipe == effective, "Unrelated recipe change")
    old_plan = load(directory / "original-certificates-plan.json", binding["originalPlanSHA256"])
    plan = load(directory / "effective-certificates-plan.json", binding["effectivePlanSHA256"])
    expected_plan = dict(old_plan, snapshot=plan["snapshot"], classification=plan["classification"])
    require(plan == expected_plan and plan["target"] == target and
            plan["snapshot"] == item(snapshot_path, "trust-snapshot.json"), "Unapproved certificate plan")
    expected_class = subprocess.check_output(["jq", "--arg", "hash", binding["profileSnapshotSHA256"],
                                              ".snapshot_sha256 = $hash", str(class_path)])
    current_class = directory / "effective-trust-classification.json"
    load(current_class, binding["effectiveClassificationSHA256"])
    require(current_class.read_bytes() == expected_class and
            plan["classification"] == item(current_class, "trust-classification.json"), "Wrong effective classification")

    old_path = directory / "original-trust-snapshot.json"
    old = load(old_path, old_plan["snapshot"]["sha256"])
    require(old_plan["snapshot"] == item(old_path, "trust-snapshot.json") and
            old_plan["classification"] == item(directory / "original-trust-classification.json", "trust-classification.json"),
            "Original certificate evidence differs")

    def records(doc):
        result = {row["path"]: row for row in doc["files"]}
        require(len(result) == len(doc["files"]), "Duplicate snapshot path")
        return result

    before, after = records(old), records(snapshot)
    require(old.keys() == snapshot.keys() == {"target", "files"}, "Unexpected trust snapshot structure")
    require(old["target"] == target_keys and before.keys() == after.keys(), "Changed snapshot membership")
    changed = sorted(k for k in before if before[k] != after[k])
    require(set(changed) <= APPLE_PATHS and changed == sorted(binding["changedSnapshotPaths"]) and
            binding["verifiedSnapshotSHA256"] == binding["profileSnapshotSHA256"] and
            len(after) == binding["verifiedSnapshotFiles"], "Unverified target snapshot correction")

    return binding, plan, official, len(after)


def validate(directory, config, construction, stage):
    binding, plan, official, snapshot_files = validate_inputs(directory, config, construction)
    result = stage["result"]
    details = result["details"]
    fingerprints = details["certificateFingerprints"]
    apple = {row["sha256"].lower() for row in official["entries"] if row.get("included") is True}
    bundle_sha = details["bundle"]["sha256"]
    require(stage["stage"] == "certificates" and stage["target"] == construction["target"] and
            stage["bootSession"] == construction["bootSession"] and
            result["bootSession"].lower() == stage["bootSession"].lower() and
            stage["priorStageSHA256"] == construction["stages"]["settings"] and
            result["verifiedSnapshotFiles"] == snapshot_files and result["defaultPythonFingerprintsVerified"] is True and
            details["plan"] == plan and details["planSHA256"] == binding["effectivePlanSHA256"] and
            details["systemRootCount"] == len(apple) == official["selected_count"] and
            fingerprints == sorted(set(fingerprints)) and apple <= set(fingerprints) and
            trust.set_digest(fingerprints) == trust.ROOT_SET_SHA256 and
            details["bundle"]["path"] == "opt/homebrew/etc/ca-certificates/cert.pem" and
            re.fullmatch("[a-f0-9]{64}", bundle_sha) and details["targetPythonVerified"] is True and
            details["targetOpenSSLVerified"] is True, "Installed certificate roots differ from approved sources")
    return {"profileSnapshotSHA256": binding["profileSnapshotSHA256"],
            "profileClassificationSHA256": binding["profileClassificationSHA256"], "rootCount": len(fingerprints),
            "fingerprintsSHA256": trust.ROOT_SET_SHA256, "bundleSHA256": bundle_sha}


def check_accepted(record, config):
    approved = profile_pins(config)
    require(all(record["certificateTrust"][key] == sha for key, sha in approved.items()),
            "Accepted certificate profile differs from the release configuration")
    expected = trust.expected_root_set(load(config / "trust-classification.json")["target"])
    for boot in record["runtime"]["certificateBoots"]:
        require(boot["fingerprintsSHA256"] == expected and
                boot["classificationSHA256"] == approved["profileClassificationSHA256"],
                "Cold-boot certificate evidence differs from the release configuration")


if __name__ == "__main__":
    check_accepted(load(Path(sys.argv[1])), Path(sys.argv[2]))
