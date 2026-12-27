#!/usr/bin/env python3
import hashlib
import json
import re
import sys
import uuid
from pathlib import Path

import stock_ca

PROFILE = "stock-protections-no-screen-recording"
BUILDS = {"26.6": "25G72", "26.6.1": "25G76", "26.7.5": "25G450", "27.3": "26C62", "27.3.1": "26C91", "27.4": "26D5036g"}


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


def upgrade_parent_reference(config, profile, parent):
    update_name = profile["updateProfile"]
    require(re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.env", update_name), "Invalid upgrade configuration")
    update = (config.parents[1] / update_name).read_text()
    pins = re.findall(r"^UPDATE_BASE_DIGEST=(sha256:[a-f0-9]{64})$", update, re.MULTILINE)
    require(len(pins) == 1, "Missing software parent pin")
    return parent["repository"] + "-base@" + pins[0]


def validate_upgraded_base(directory, config, profile, publication, evidence):
    target = profile["target"]
    require(evidence["schemaVersion"] == 1 and evidence["target"] == target and
            evidence["variant"] == "base" and evidence["stage"] == "native-upgrade" and
            evidence["baseSecurityProfile"] == PROFILE and evidence["method"] == "installer" and
            evidence["vmStarted"] is True and evidence["finalStopped"] is True and
            evidence["parentUnchanged"] is True and evidence["preservedBaseTools"] is True,
            "Invalid native Base upgrade")
    name = profile["updateBaseProfile"]
    require(re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", name), "Invalid upgrade parent profile")
    parent = read(config.parent / name / "profile.json")
    require(parent["baseSecurityProfile"] == PROFILE and parent["repository"] == profile["repository"] and
            parent["target"] == evidence["parentTarget"] and
            tuple(map(int, target["version"].split("."))) > tuple(map(int, parent["target"]["version"].split("."))),
            "Wrong protected upgrade parent")
    require(evidence["parentReference"] == upgrade_parent_reference(config, profile, parent), "Unbound upgrade parent")
    require(digest(evidence["parentConfigurationSHA256"]) and digest(evidence["certificateTrustSHA256"]),
            "Missing upgrade evidence digests")
    configuration = read(directory / "parent-configuration.json", evidence["parentConfigurationSHA256"])
    labels = configuration["config"]["Labels"]
    require(configuration["architecture"] == "arm64" and configuration["os"] == "darwin" and
            all(labels.get("dev.macos-image." + key) == value for key, value in {
                "version": parent["target"]["version"], "build": parent["target"]["build"],
                "variant": "base", "base-security-profile": PROFILE}.items()), "Wrong parent configuration")
    trust = validate_installed_trust(directory, config, target, evidence)
    return {"baseSecurityProfile": PROFILE, "constructionSHA256": publication["constructionSHA256"],
            "construction": evidence, "certificateTrust": trust}


def validate_installed_trust(directory, config, target, evidence):
    require(digest(evidence["certificateTrustSHA256"]), "Missing installed trust digest")
    trust = read(directory / "native-certificate-trust.json", evidence["certificateTrustSHA256"])
    uuid.UUID(trust["bootSession"])
    profile_pins = stock_ca.profile_pins(config)
    official = read(config / "trust-classification.json")
    snapshot = read(config / "trust-snapshot.json")
    require(official["target"] == snapshot["target"] == {
                "product_version": target["version"], "product_build": target["build"]}, "Wrong target trust inputs")
    expected = stock_ca.trust.expected_root_set(official["target"])
    require(trust["classificationSHA256"] == profile_pins["profileClassificationSHA256"] and
            trust["fingerprintsSHA256"] == expected and trust["pythonDefaultMatches"] is True and
            trust["appleRoots"] == official["selected_count"] == 156 and trust["rootCount"] == 188 and
            digest(trust["bundleSHA256"]), "Unexpected upgraded CA bundle")
    return dict(profile_pins, bundleSHA256=trust["bundleSHA256"], fingerprintsSHA256=expected)


def validate_software_base(directory, config, profile, publication, evidence):
    target = profile["target"]
    require(evidence["schemaVersion"] == 1 and evidence["target"] == target and
            evidence["variant"] == "base" and evidence["stage"] == "native-software-layer" and
            evidence["baseSecurityProfile"] == PROFILE and evidence["method"] == "accepted-software-layer" and
            all(evidence[key] is True for key in ("vmStarted", "finalStopped", "parentUnchanged",
                "softwareParentUnchanged", "preservedBaseTools")), "Invalid Base software construction")
    name = profile["updateBaseProfile"]
    require(re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", name), "Invalid software parent profile")
    parent = read(config.parent / name / "profile.json")
    require(parent["baseSecurityProfile"] == PROFILE and parent["repository"] == profile["repository"] and
            parent["target"] == evidence["softwareParentTarget"] and
            parent["target"]["version"].split(".")[0] == target["version"].split(".")[0], "Wrong software parent")
    require(evidence["parentReference"] == profile["nativeVanilla"] and
            re.fullmatch(re.escape(profile["repository"] + "-vanilla@sha256:") + "[a-f0-9]{64}", evidence["parentReference"]) and
            evidence["softwareParentReference"] == upgrade_parent_reference(config, profile, parent) and
            re.fullmatch(re.escape(parent["repository"] + "-base@sha256:") + "[a-f0-9]{64}", evidence["softwareParentReference"]),
            "Unbound software construction parents")
    for kind, expected, variant in (("system", target, "vanilla"), ("software", parent["target"], "base")):
        sha = evidence[kind + "ParentConfigurationSHA256"]
        require(digest(sha), "Missing parent configuration digest")
        configuration = read(directory / (kind + "-parent-configuration.json"), sha)
        labels = configuration["config"]["Labels"]
        require(configuration["architecture"] == "arm64" and configuration["os"] == "darwin" and
                all(labels.get("dev.macos-image." + key) == value for key, value in {
                    "version": expected["version"], "build": expected["build"], "variant": variant}.items()),
                "Wrong software construction parent configuration")
        if kind == "software":
            require(labels.get("dev.macos-image.base-security-profile") == PROFILE, "Unprotected software parent")
    for key in ("softwareInstallationSHA256", "softwareConfigurationSHA256"):
        require(digest(evidence[key]), "Missing software installation digest")
    installed = read(directory / "software-installation.json", evidence["softwareInstallationSHA256"])
    configured = read(directory / "software-configuration.json", evidence["softwareConfigurationSHA256"])
    require(installed["method"] == "accepted-base-software" and installed["transfer"] == "native-tar-over-ssh" and
            installed["sourceReadOnly"] is True and installed["archiveExit"] == installed["extractionExit"] == 0 and
            installed["target"] == configured["target"] == target and installed["sourceTarget"] == parent["target"] and
            installed["homebrewRevision"] == configured["homebrewRevision"] == profile["homebrewCommit"] and
            configured["configured"] is True and configured["sipEnabled"] is True and
            configured["authenticatedRootEnabled"] is True and configured["ruby"] == "4.0.10" and
            configured["rubygems"] == "4.0.20" and configured["python"] == "3.15.3", "Unverified Base software")
    require(installed["paths"] == read(config.parent / "base-software-paths.json"), "Unexpected software paths")
    trust = validate_installed_trust(directory, config, target, evidence)
    return {"baseSecurityProfile": PROFILE, "constructionSHA256": publication["constructionSHA256"],
            "construction": evidence, "certificateTrust": trust}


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
    if profile.get("baseConstruction") == "accepted-software-layer":
        return validate_software_base(directory, config, profile, publication, evidence)
    if profile.get("updateBaseProfile") is not None:
        return validate_upgraded_base(directory, config, profile, publication, evidence)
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
