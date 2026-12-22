#!/usr/bin/env python3
import hashlib
import json
import re
import sys
import uuid
from pathlib import Path

import stock_ca

PROFILE = "stock-protections-no-screen-recording"
BUILDS = {"26.6": "25G72", "26.6.1": "25G76", "27.3": "26C62", "27.3.1": "26C91", "27.4": "26D5036g"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def read(path, expected=None):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 2**20,
            f"Missing or invalid receipt: {path.name}")
    data = path.read_bytes()
    if expected is not None:
        require(hashlib.sha256(data).hexdigest() == expected, f"Changed receipt: {path.name}")
    return json.loads(data)


def validate_native_base(directory, config, target, publication, evidence):
    require(evidence["target"] == target and evidence["variant"] == "base" and
            evidence["stage"] == "base-final" and evidence["schemaVersion"] == 1 and
            evidence["baseSecurityProfile"] == PROFILE and evidence["vmStarted"] is False and
            evidence["finalStopped"] is True, "Invalid native Base construction")
    build = read(directory / "native-build.json", evidence["buildJournalSHA256"])
    recipe = read(directory / "native-recipe.json", evidence["recipeSHA256"])
    names = ["base-static", "base-bootstrap", "base-bottles", "base-ruby", "base-packages",
             "base-taps", "base-gcm", "base-security", "base-system-settings", "base-certificates", "base-cleanup"]
    result = build["result"]
    require(build["operation"] == "base-build" and build["status"] == "complete" and build["vmStarted"] is False and
            result["target"] == recipe["target"] == target and result["baseComplete"] is True and
            result["runtimeVerified"] is False and result["vmStarted"] is False and
            result["stages"] == names and result["recipeSHA256"] == evidence["recipeSHA256"],
            "Incomplete native Base build")
    require(set(evidence["stages"]) == {"security", "settings", "certificates", "cleanup"}, "Incomplete native stages")
    receipts = {}
    for name, operation in zip(("security", "settings", "certificates", "cleanup"), names[-4:]):
        journal = read(directory / ("native-" + name + ".json"), evidence["stages"][name])
        stage = journal["result"]
        require(journal["operation"] == operation and journal["status"] == "complete" and journal["vmStarted"] is False
                and stage["target"] == target and stage["vmStarted"] is False and stage["originalsUnchanged"] is True,
                "Invalid native " + name + " stage")
        receipts[name] = stage
    require(receipts["cleanup"]["files"] == result["files"], "Base output differs from cleanup")
    original_boot = read(directory / "native-boot.json", evidence["bootReceiptSHA256"])
    security = receipts["security"]["details"]
    require(original_boot["profile"]["release"] == target and security["auxiliarySHA256"] == original_boot["auxiliary"]["sha256"]
            and security["plan"] == read(config / "security.json") and security["screenRecordingPregrantApplied"] is False,
            "Base boot or privacy policy differs from Vanilla")
    require(receipts["settings"]["details"]["plan"] == read(config / "settings.json"), "Wrong Base settings")
    ca = receipts["certificates"]["details"]
    pins = stock_ca.profile_pins(config)
    official = read(config / "trust-classification.json")
    apple = {entry["sha256"].lower() for entry in official["entries"] if entry.get("included") is True}
    fingerprints = [value.lower() for value in ca["certificateFingerprints"]]
    expected = stock_ca.trust.expected_root_set(official["target"])
    require(ca["plan"]["target"] == target and ca["plan"]["snapshot"]["sha256"] == pins["profileSnapshotSHA256"]
            and ca["planSHA256"] == stock_ca.plan_record(recipe)["sha256"] and ca["systemRootCount"] == len(apple)
            and len(set(fingerprints)) == len(fingerprints) and apple <= set(fingerprints)
            and stock_ca.trust.set_digest(fingerprints) == expected and digest(ca["bundle"]["sha256"])
            and ca["targetOpenSSLVerified"] is True and ca["targetPythonVerified"] is True, "Unexpected native CA bundle")
    return {"baseSecurityProfile": PROFILE, "constructionSHA256": publication["constructionSHA256"],
            "construction": evidence, "certificateTrust": dict(pins, bundleSHA256=ca["bundle"]["sha256"],
                                                               fingerprintsSHA256=expected)}


def validate(directory, profile, variant):
    target = profile["target"]
    require(BUILDS.get(target["version"]) == target["build"] and profile["baseSecurityProfile"] == PROFILE,
            "Unsupported stock target")
    publication = read(directory / "publication.json")
    native = target["version"] in ("27.3", "27.3.1", "27.4")
    started = not (native and variant == "base")
    require(publication["target"] == target and publication["variant"] == variant and
            publication["baseSecurityProfile"] == PROFILE and publication["vmStarted"] is started and
            publication["runtimeVerified"] is False, "Unexpected stock candidate")
    profile_name = "27.4-beta1" if target["version"] == "27.4" else target["version"]
    config = Path(__file__).resolve().parents[2] / "config/miso" / profile_name
    if variant == "xcode":
        parent = publication["parentReference"]
        require(re.fullmatch(re.escape(profile["repository"] + "-base@sha256:") + "[a-f0-9]{64}", parent),
                "Unbound stock Base parent")
        result = {"baseSecurityProfile": PROFILE, "parentReference": parent, "certificateTrust": stock_ca.profile_pins(config)}
        if publication.get("xcodeFlavor") == "slim" and profile.get("xcodeSlimGuestSIP") == "disabled":
            result["guestSecurityProfile"] = "sip-disabled-no-screen-recording"
        return result

    require(variant == "base" and digest(publication["constructionSHA256"]), "Missing Base construction digest")
    evidence = read(directory / "construction.json", publication["constructionSHA256"])
    if native:
        return validate_native_base(directory, config, target, publication, evidence)
    require(evidence["target"] == target and evidence["variant"] == "base" and
            evidence["schemaVersion"] == 1 and evidence["stage"] == "base-final" and
            evidence["baseSecurityProfile"] == PROFILE and evidence["vmStarted"] is True and
            evidence["finalStopped"] is True, "Unexpected Base construction")
    uuid.UUID(evidence["bootSession"])
    source = evidence["source"]
    require(all(re.fullmatch("[1-9][0-9]*-[1-9][0-9]*", source[key]) for key in ("applicationRun", "bottleRun"))
            and type(source["applicationArtifactID"]) is int and source["applicationArtifactID"] > 0 and
            all(digest(source[key]) for key in ("applicationCheckpointSHA256", "source03ManifestSHA256",
                                                "recipeSHA256")), "Invalid application source")
    checkpoint = read(directory / "application-checkpoint.json", source["applicationCheckpointSHA256"])
    result = checkpoint["result"]
    require(result["target"] == target and result["stage"] == "base-applications" and
            result["baseComplete"] is False and result["source03ManifestSHA256"] == source["source03ManifestSHA256"]
            and result["recipeSHA256"] == source["recipeSHA256"] and
            checkpoint["source"]["sourceRun"] == source["bottleRun"], "Wrong application checkpoint")
    stages = evidence["stages"]
    require(stages.keys() == {"security", "settings", "certificates", "cleanup"}, "Incomplete Base finalization")
    for stage, sha in stages.items():
        require(digest(sha), f"Invalid stage digest: {stage}")
        receipt = read(directory / (stage + ".json"), sha)
        if stage == "certificates":
            trust = stock_ca.validate(directory, config, evidence, receipt)
        if stage == "security":
            require(digest(receipt["inheritedPolicyMigrationSHA256"]), "Missing inherited policy assessment")
            migration = read(directory / "screen-policy-migration.json", receipt["inheritedPolicyMigrationSHA256"])
            require(migration["target"] == target and migration["schemaVersion"] == 1 and
                    migration["readonlyVerified"] is True and migration["otherPolicyPreserved"] is True and
                    ((migration["projectScreenRecordingGrantRemoved"] is True and digest(migration["beforeSHA256"]) and
                      digest(migration["afterSHA256"]) and migration["beforeSHA256"] != migration["afterSHA256"]) or
                     (migration["projectScreenRecordingGrantRemoved"] is False and migration["priorProjectGrantAbsent"] is True
                      and (migration["beforeSHA256"] is None or digest(migration["beforeSHA256"]))
                      and migration["beforeSHA256"] == migration["afterSHA256"])), "Unverified inherited policy migration")
            require(receipt["stage"] == stage and receipt["target"] == target and
                    receipt["baseSecurityProfile"] == PROFILE and receipt["bootSession"] == evidence["bootSession"] and
                    receipt["sipEnabled"] is True and receipt["authenticatedRootEnabled"] is True and
                    receipt["screenRecordingPregrantApplied"] is False, "Incorrect Base security stage")
    return {"baseSecurityProfile": PROFILE, "constructionSHA256": publication["constructionSHA256"],
            "construction": evidence, "certificateTrust": trust}


if __name__ == "__main__":
    print(json.dumps(validate(Path(sys.argv[1]), read(Path(sys.argv[2])), sys.argv[3])))
