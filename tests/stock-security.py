#!/usr/bin/env python3
import copy
import hashlib
import importlib.util
import io
import json
import plistlib
import sqlite3
import subprocess
import tempfile
import unittest
import uuid
from unittest.mock import patch
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci/acceptance"))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


privacy = load("privacy", "ci/acceptance/stock-privacy.py")
migration = load("migration", "ci/stock-policy-migration.py")


spotlight_probe = load("spotlight_indexing", "scripts/guest/spotlight-indexing.py")


class SimulatorRegistrationTests(unittest.TestCase):
    def test_retire_only_unusable_registrations_for_the_same_native_asset(self):
        finalizer = load("simulator_finalizer", "scripts/guest/finalize-simulator-runtimes.py")
        expected = {"24C64": {"platform": "iOS", "version": "27.3"}}
        current = dict(build="24C64", version="27.3", identifier="new", state="Ready", deletable=True,
                       kind="Patchable Cryptex Disk Image", path="/System/Library/AssetsV2/runtime.asset/AssetData",
                       platformIdentifier="com.apple.platform.iphonesimulator",
                       runtimeIdentifier="com.apple.CoreSimulator.SimRuntime.iOS-27-3")
        old = dict(current, identifier="old", state="Unusable")
        self.assertEqual(finalizer.registrations([current, old], expected), ([current], ["old"]))
        self.assertEqual(finalizer.registrations([current], expected), ([current], []))
        for key, value in (("state", "Ready"), ("state", "Copying"), ("path", "/other"), ("deletable", False)):
            self.assertEqual(finalizer.registrations([current, dict(old, **{key: value})], expected), ([], []))
        standalone = dict(current, path="/Library/Developer/CoreSimulator/Cryptex/Images/runtime")
        self.assertEqual(finalizer.registrations([standalone], expected), ([standalone], []))
        self.assertEqual(finalizer.registrations([standalone, dict(standalone, identifier="old", state="Unusable")],
                                               expected), ([], []))


class PairedRecoveryTests(unittest.TestCase):
    def test_requires_the_boot_assets_together_in_the_current_volume_group(self):
        inspector = load("paired_recovery", "scripts/guest/check-paired-recovery.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            group = str(uuid.uuid4()).upper()
            assets = ("System/Library/Caches/apticket.der", "System/Library/Caches/com.apple.kernelcaches/kernelcache",
                      "usr/standalone/firmware/arm64eBaseSystem.dmg")
            for index, asset in enumerate(assets):
                path = root / group / "boot" / str(index) / asset
                path.parent.mkdir(parents=True)
                path.touch()
            self.assertFalse(inspector.has_boot_assets(root, group))
            for asset in assets:
                path = root / group / "boot" / "current" / asset
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            self.assertTrue(inspector.has_boot_assets(root, group))
            self.assertFalse(inspector.has_boot_assets(root, str(uuid.uuid4()).upper()))


class SpotlightTests(unittest.TestCase):
    def test_retries_transient_disable_errors_before_verifying_the_state(self):
        path = "/System/Volumes/Preboot"
        disabled = path + ":\n\tIndexing disabled.\n"
        for message in ("Error: unknown indexing state.", "Index is already changing state"):
            with self.subTest(message=message):
                responses = iter([subprocess.CompletedProcess("mdutil", 1, path + ":\n" + message, ""),
                                  subprocess.CompletedProcess("mdutil", 0, disabled, ""),
                                  subprocess.CompletedProcess("mdutil", 0, disabled, "")])

                def execute(args, **options):
                    result = next(responses)
                    if options.get("check"):
                        result.check_returncode()
                    return result

                with patch.object(spotlight_probe, "volume_info", return_value={"mountPoint": path}), \
                        patch.object(spotlight_probe.subprocess, "run", side_effect=execute) as run, \
                        patch.object(spotlight_probe.time, "monotonic", side_effect=[0, 1]), \
                        patch.object(spotlight_probe.time, "sleep") as sleep, patch("sys.stderr", io.StringIO()):
                    self.assertEqual(spotlight_probe.check_volume(path, True)["status"], "Indexing disabled.")
                    self.assertEqual([call.args[0][-3:] for call in run.call_args_list],
                                     [["-i", "off", path], ["-i", "off", path], ["/usr/bin/mdutil", "-s", path]])
                    sleep.assert_called_once_with(5)

    def test_rejects_unrelated_disable_errors_and_expired_transitions(self):
        for output, elapsed in (("Operation not permitted", 1), ("unknown indexing state", 121)):
            with self.subTest(output=output), \
                    patch.object(spotlight_probe, "volume_info", return_value={}), \
                    patch.object(spotlight_probe.subprocess, "run", return_value=subprocess.CompletedProcess("mdutil", 1, output, "")), \
                    patch.object(spotlight_probe.time, "monotonic", side_effect=[0, elapsed]), \
                    patch.object(spotlight_probe.time, "sleep") as sleep, patch("sys.stderr", io.StringIO()):
                with self.assertRaises(subprocess.CalledProcessError):
                    spotlight_probe.check_volume("/System/Volumes/Preboot", True)
                sleep.assert_not_called()

    def test_rejects_a_changed_volume_before_retrying(self):
        with patch.object(spotlight_probe, "volume_info", side_effect=[{"device": "one"}, {"device": "one"}, {"device": "two"}]), \
                patch.object(spotlight_probe.subprocess, "run", return_value=subprocess.CompletedProcess("mdutil", 1, "unknown indexing state", "")) as run, \
                patch.object(spotlight_probe.time, "monotonic", side_effect=[0, 1]), \
                patch.object(spotlight_probe.time, "sleep"), patch("sys.stderr", io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "Mounted volume changed"):
                spotlight_probe.check_volume("/System/Volumes/Preboot", True)
            run.assert_called_once()

    def test_successful_disable_still_requires_explicit_disabled_status(self):
        path = "/System/Volumes/Preboot"
        with patch.object(spotlight_probe, "volume_info", return_value={}), \
                patch.object(spotlight_probe.subprocess, "run", side_effect=[
                    subprocess.CompletedProcess("mdutil", 0, "", ""),
                    subprocess.CompletedProcess("mdutil", 0, path + ":\n\tIndexing enabled.\n", "")]), \
                patch.object(spotlight_probe.time, "monotonic", side_effect=[0, 1]), patch("sys.stderr", io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "Indexing enabled"):
                spotlight_probe.check_volume(path, True)

    def test_beta_build_requires_the_exact_expected_identity(self):
        session = str(uuid.uuid4())
        for expected in ("26D5036g", "26C62"):
            with patch.object(spotlight_probe.subprocess, "check_output", side_effect=["26D5036g", session]), \
                    patch.dict(spotlight_probe.os.environ, {"SPOTLIGHT_MODE": "verify", "EXPECTED_BUILD": expected}), \
                    patch.object(spotlight_probe, "check_volume", return_value={}) as inspect, patch("builtins.print") as emit:
                if expected == "26D5036g":
                    spotlight_probe.main()
                    self.assertEqual(inspect.call_count, 3)
                    self.assertEqual(json.loads(emit.call_args.args[0])["build"], expected)
                else:
                    with self.assertRaises(ValueError):
                        spotlight_probe.main()
                    inspect.assert_not_called()

    def test_requires_explicit_disabled_state_for_the_requested_mount(self):
        path = "/System/Volumes/Data"
        self.assertTrue(spotlight_probe.indexing_disabled(path, path + ":\n\tIndexing disabled.\n"))
        self.assertTrue(spotlight_probe.indexing_disabled(path, path + ":\n\tIndexing and searching disabled.\n"))
        for text in (path + ":\n\tError: unknown indexing state.\n", "/:\n\tIndexing disabled.\n",
                     path + ":\n\tIndexing enabled.\n", path + ":\nError: -400\nIndexing disabled."):
            self.assertFalse(spotlight_probe.indexing_disabled(path, text))


class StockPolicyTest(unittest.TestCase):
    def test_migration_preserves_other_service_and_rejects_unrelated_content(self):
        grants = {"PostEvent": [migration.AGENT], "ScreenCapture": [migration.AGENT]}
        raw = plistlib.dumps({"Services": grants}, fmt=plistlib.FMT_BINARY)
        result = migration.revised(raw, migration.sha(raw))
        self.assertEqual(plistlib.loads(result), {"Services": {"PostEvent": [migration.AGENT]}})
        with self.assertRaises(ValueError):
            migration.revised(raw, "0" * 64)
        grants["ScreenCapture"].append({"Allowed": True, "Identifier": "test.unknown"})
        raw = plistlib.dumps({"Services": grants})
        with self.assertRaises(ValueError):
            migration.revised(raw, migration.sha(raw))

    def test_store_includes_committed_wal_and_leaves_source_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            volume = Path(tmp)
            rel = Path("Library/Application Support/com.apple.TCC")
            db = volume / rel / "TCC.db"
            db.parent.mkdir(parents=True)
            with sqlite3.connect(db) as writer:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute("CREATE TABLE access(service TEXT, client TEXT, auth_value INTEGER)")
                writer.commit()
                writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                writer.execute("INSERT INTO access VALUES ('other','ordinary',2)")
                writer.commit()
                self.assertEqual(privacy.audit(volume)["system"]["explicitAllowCount"], 0)
                writer.execute("INSERT INTO access VALUES (?,?,?)", ("kTCCServiceScreenCapture", "test.client", 2))
                writer.commit()
                before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in (db, db.with_name("TCC.db-wal"))}
                with self.assertRaisesRegex(ValueError, "test.client"):
                    privacy.audit(volume)
                self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                                          for p in (db, db.with_name("TCC.db-wal"))})

    def test_scope_rejects_unknown_grants_and_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = Path("Library/Application Support/com.apple.TCC")
            folder = root / rel
            folder.mkdir(parents=True)
            policy = folder / "SiteOverrides.plist"
            policy.write_bytes(plistlib.dumps({"Services": {"ScreenCapture": [migration.AGENT]}}))
            with self.assertRaisesRegex(ValueError, "policy present"):
                privacy.audit(root)
            policy.unlink()
            (folder / "TCC.db").symlink_to(root / "other")
            with self.assertRaisesRegex(ValueError, "Invalid guest privacy evidence"):
                privacy.audit(root)

    def test_construction_requires_matching_stage_and_source_bytes(self):
        construction = load("construction", "ci/acceptance/stock-construction.py")
        target = {"version": "26.6", "build": "25G72"}
        policy = construction.PROFILE
        session = "18af4ada-6b4e-4506-a6cb-fc97d0a10d01"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def save(name, obj):
                raw = json.dumps(obj).encode()
                (root / name).write_bytes(raw)
                return hashlib.sha256(raw).hexdigest()

            source = {"applicationRun": "140-1", "bottleRun": "139-1", "applicationArtifactID": 123,
                      "source03ManifestSHA256": "5" * 64, "recipeSHA256": "6" * 64}
            source["applicationCheckpointSHA256"] = save("application-checkpoint.json", {
                "source": {"sourceRun": "139-1"}, "result": {"target": target, "stage": "base-applications",
                    "baseComplete": False, "recipeSHA256": source["recipeSHA256"],
                    "source03ManifestSHA256": source["source03ManifestSHA256"]}})
            stages = {name: save(name + ".json", {"stage": name}) for name in ("settings", "certificates", "cleanup")}
            previous = save("screen-policy-migration.json", {"schemaVersion": 1, "target": target, "readonlyVerified": True,
                "otherPolicyPreserved": True, "projectScreenRecordingGrantRemoved": True,
                "beforeSHA256": "1" * 64, "afterSHA256": "2" * 64})
            stages["security"] = save("security.json", {"stage": "security", "target": target,
                "baseSecurityProfile": policy, "bootSession": session, "sipEnabled": True, "authenticatedRootEnabled": True,
                "screenRecordingPregrantApplied": False, "inheritedPolicyMigrationSHA256": previous})
            provenance = {"schemaVersion": 1, "stage": "base-final", "target": target, "variant": "base",
                          "baseSecurityProfile": policy, "vmStarted": True, "finalStopped": True,
                          "bootSession": session, "source": source, "stages": stages}
            sha = save("construction.json", provenance)
            publication = {"target": target, "variant": "base", "vmStarted": True, "runtimeVerified": False,
                           "baseSecurityProfile": policy, "constructionSHA256": sha}
            save("publication.json", publication)
            profile = {"target": target, "baseSecurityProfile": policy}
            with patch.object(construction.stock_ca, "validate", return_value={"rootCount": 188}) as ca:
                self.assertEqual(construction.validate(root, profile, "base")["constructionSHA256"], sha)
                ca.assert_called_once()
            save("certificates.json", {"changed": True})
            with self.assertRaisesRegex(ValueError, "Changed receipt"):
                construction.validate(root, profile, "base")

    def test_native_upgrade_binds_parent_and_fresh_trust_evidence(self):
        construction = load("construction", "ci/acceptance/stock-construction.py")
        config = ROOT / "config/miso/26.7.5"
        profile = json.loads((config / "profile.json").read_text())
        profile.pop("baseConstruction", None)
        parent = json.loads((config.parent / "26.6.1/profile.json").read_text())
        pins = construction.stock_ca.profile_pins(config)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def save(name, value):
                raw = json.dumps(value).encode()
                (root / name).write_bytes(raw)
                return hashlib.sha256(raw).hexdigest()

            configuration = {"architecture": "arm64", "os": "darwin", "config": {"Labels": {
                "dev.macos-image." + key: value for key, value in {
                    "version": "26.6.1", "build": "25G76", "variant": "base",
                    "base-security-profile": construction.PROFILE}.items()}}}
            trust = {"bootSession": str(uuid.uuid4()), "classificationSHA256": pins["profileClassificationSHA256"],
                     "fingerprintsSHA256": construction.stock_ca.trust.ROOT_SET_SHA256,
                     "bundleSHA256": "1" * 64, "appleRoots": 156, "rootCount": 188, "pythonDefaultMatches": True}
            evidence = {"schemaVersion": 1, "target": profile["target"], "variant": "base", "stage": "native-upgrade",
                        "baseSecurityProfile": construction.PROFILE, "method": "installer", "vmStarted": True,
                        "finalStopped": True, "parentUnchanged": True, "preservedBaseTools": True,
                        "parentTarget": parent["target"],
                        "parentReference": parent["repository"] + "-base@sha256:9dc793b2a5f012b2ca0bbd909cb43663e4af2961b3491824408723dd9b4abd2e",
                        "parentConfigurationSHA256": save("parent-configuration.json", configuration),
                        "certificateTrustSHA256": save("native-certificate-trust.json", trust)}

            def validate(value):
                save("publication.json", {"target": profile["target"], "variant": "base", "vmStarted": True,
                     "runtimeVerified": False, "baseSecurityProfile": construction.PROFILE,
                     "constructionSHA256": save("construction.json", value)})
                return construction.validate(root, profile, "base")

            self.assertEqual(validate(evidence)["certificateTrust"]["bundleSHA256"], trust["bundleSHA256"])
            for key, value in (("vmStarted", False), ("finalStopped", False), ("parentUnchanged", False),
                               ("preservedBaseTools", False), ("parentReference", parent["repository"] + "-base@sha256:" + "0" * 64),
                               ("parentTarget", profile["target"])):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    validate(dict(evidence, **{key: value}))
            for key, value in (("pythonDefaultMatches", False), ("classificationSHA256", "0" * 64),
                               ("fingerprintsSHA256", "0" * 64), ("rootCount", 187)):
                changed = save("native-certificate-trust.json", dict(trust, **{key: value}))
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "Unexpected upgraded CA"):
                    validate(dict(evidence, certificateTrustSHA256=changed))
            with self.assertRaisesRegex(ValueError, "Changed receipt"):
                validate(evidence)

    def test_software_base_binds_both_parents_and_restricts_copied_paths(self):
        construction = load("construction", "ci/acceptance/stock-construction.py")
        config = ROOT / "config/miso/26.7.5"
        profile = json.loads((config / "profile.json").read_text())
        parent = json.loads((config.parent / profile["updateBaseProfile"] / "profile.json").read_text())
        pins = construction.stock_ca.profile_pins(config)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def save(name, value):
                raw = json.dumps(value).encode()
                (root / name).write_bytes(raw)
                return hashlib.sha256(raw).hexdigest()

            evidence = dict(schemaVersion=1, target=profile["target"], variant="base", stage="native-software-layer",
                method="accepted-software-layer", baseSecurityProfile=construction.PROFILE, vmStarted=True,
                finalStopped=True, parentUnchanged=True, softwareParentUnchanged=True, preservedBaseTools=True,
                parentReference=profile["nativeVanilla"], softwareParentTarget=parent["target"],
                softwareParentReference=construction.upgrade_parent_reference(config, profile, parent))
            for kind, target, variant in (("system", profile["target"], "vanilla"), ("software", parent["target"], "base")):
                labels = {"dev.macos-image." + key: value for key, value in
                          dict(target, variant=variant, **{"base-security-profile": construction.PROFILE}).items()}
                evidence[kind + "ParentConfigurationSHA256"] = save(kind + "-parent-configuration.json",
                    {"architecture": "arm64", "os": "darwin", "config": {"Labels": labels}})
            installation = dict(method="accepted-base-software", transfer="native-tar-over-ssh", sourceReadOnly=True,
                archiveExit=0, extractionExit=0, target=profile["target"], sourceTarget=parent["target"],
                homebrewRevision=profile["homebrewCommit"], paths=json.loads((config.parent / "base-software-paths.json").read_text()))
            configuration = dict(target=profile["target"], homebrewRevision=profile["homebrewCommit"], configured=True,
                sipEnabled=True, authenticatedRootEnabled=True, ruby="4.0.10", rubygems="4.0.20", python="3.15.3")
            evidence["softwareInstallationSHA256"] = save("software-installation.json", installation)
            evidence["softwareConfigurationSHA256"] = save("software-configuration.json", configuration)
            evidence["certificateTrustSHA256"] = save("native-certificate-trust.json", dict(bootSession=str(uuid.uuid4()),
                classificationSHA256=pins["profileClassificationSHA256"], fingerprintsSHA256=construction.stock_ca.trust.ROOT_SET_SHA256,
                bundleSHA256="1" * 64, appleRoots=156, rootCount=188, pythonDefaultMatches=True))

            def validate(value):
                save("publication.json", dict(target=profile["target"], variant="base", vmStarted=True,
                    runtimeVerified=False, baseSecurityProfile=construction.PROFILE,
                    constructionSHA256=save("construction.json", value)))
                return construction.validate(root, profile, "base")

            self.assertEqual(validate(evidence)["construction"]["parentReference"], profile["nativeVanilla"])
            for key, value in (("parentUnchanged", False), ("softwareParentUnchanged", False),
                               ("parentReference", parent["nativeBase"]), ("softwareParentReference", parent["nativeBase"])):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    validate(dict(evidence, **{key: value}))
            for key, value in (("sourceReadOnly", False), ("extractionExit", 1),
                               ("paths", installation["paths"] + ["private/var/db/dslocal"]),
                               ("paths", installation["paths"][:-1])):
                changed = save("software-installation.json", dict(installation, **{key: value}))
                with self.subTest(key=key), self.assertRaises(ValueError):
                    validate(dict(evidence, softwareInstallationSHA256=changed))
            save("software-installation.json", installation)
            for key, value in (("python", "3.15.2"), ("sipEnabled", False), ("homebrewRevision", "0" * 40)):
                changed = save("software-configuration.json", dict(configuration, **{key: value}))
                with self.subTest(key=key), self.assertRaises(ValueError):
                    validate(dict(evidence, softwareConfigurationSHA256=changed))
            with self.assertRaisesRegex(ValueError, "Changed receipt"):
                validate(evidence)

    def test_promotion_checks_both_real_sessions_and_stopped_grants(self):
        profile = "stock-protections-no-screen-recording"
        sessions = ["33b9b024-d76f-468c-b75b-2f995fe7c37a", "ed7279ce-361f-41d7-b0bb-2f9ff2be146f"]
        checks = """health-boot-1 health-boot-2 original-requirements compile health final-desktop
            credential-rotation-before-cold-boot credential-rotation-after-cold-boot remote-authentication
            time-machine stock-trust-1 stock-trust-2 stock-protections-1 stock-protections-2 base-tools bootstrap-runtime safari-service""".split()
        for version, (build, _, _) in migration.TARGETS.items():
            target = {"version": version, "build": build}
            record = {"target": target, "baseSecurityProfile": profile, "constructionVMStarted": True,
                "constructionSHA256": "4" * 64, "construction": {"target": target, "baseSecurityProfile": profile,
                "stage": "base-final", "vmStarted": True, "finalStopped": True,
                "source": {"applicationCheckpointSHA256": "5" * 64},
                "stages": {n: "6" * 64 for n in ("security", "settings", "certificates", "cleanup")}},
                "runtime": {"exitCode": 0, "manualGuestRepair": False, "authenticationVerified": True,
                    "bootEvents": {"acceptance": 2}, "checks": checks[:], "securityProfile": profile,
                    "timeMachine": {"mode":"unconfigured","configuredDestinations":0,"backupRunning":False},
                    "securityBoots": [{"bootSession": sess, "sipEnabled": True, "authenticatedRootEnabled": True,
                        "loginUsers": ["admin"], "sshProbeScreenRecordingAllowed": False} for sess in sessions],
                    "stoppedPrivacy": {"dataVolumeUUID": sessions[0], "stores": {n: {"databasePresent": True,
                        "explicitAllowCount": 0, "overrideFiles": []} for n in ("system", "admin")}}}}

            record["construction"]["certificateInputsSHA256"] = "2" * 64
            record["certificateTrust"] = {"profileSnapshotSHA256": "1" * 64,
                "profileClassificationSHA256": "2"*64, "bundleSHA256": "3"*64, "fingerprintsSHA256": "4"*64}
            record["runtime"]["certificateBoots"] = [
                {"bootSession": sess, "classificationSHA256": "2"*64, "fingerprintsSHA256": "4"*64,
                 "bundleSHA256": "3"*64, "appleRoots": 156, "rootCount": 188, "pythonDefaultMatches": True}
                for sess in sessions]

            def qualifies(data, variant="base"):
                proc = subprocess.run(["jq", "-e", "--arg", "variant", variant, "-f",
                                      str(ROOT / "ci/acceptance/two-boot.jq")], input=json.dumps(data),
                                      text=True, capture_output=True)
                return proc.returncode == 0

            self.assertTrue(qualifies(record))
            for key, value in (("rootCount", 187), ("bundleSHA256", "0"*64), ("pythonDefaultMatches", False),
                               ("classificationSHA256", "0"*64), ("bootSession", sessions[0])):
                bad = copy.deepcopy(record)
                bad["runtime"]["certificateBoots"][1][key] = value
                self.assertFalse(qualifies(bad))
            for key, value in (("sipEnabled", False), ("authenticatedRootEnabled", False), ("loginUsers", ["other"]),
                               ("sshProbeScreenRecordingAllowed", True), ("bootSession", sessions[0])):
                bad = copy.deepcopy(record)
                bad["runtime"]["securityBoots"][1][key] = value
                self.assertFalse(qualifies(bad))
            bad = copy.deepcopy(record)
            bad["runtime"]["stoppedPrivacy"]["stores"]["admin"]["explicitAllowCount"] = 1
            self.assertFalse(qualifies(bad))
            for key, value in (("mode","unknown"), ("configuredDestinations",1), ("backupRunning",True)):
                bad = copy.deepcopy(record)
                bad["runtime"]["timeMachine"][key] = value
                self.assertFalse(qualifies(bad))
            record["runtime"]["checks"] += ["runtime-startup", "xcode-tools", "xcode-ddi", "mobile-tools", "simulator-ios-23A1"]
            self.assertFalse(qualifies(record, "xcode"))
            record["parentReference"] = "ghcr.io/minimillionaire/macos-tahoe-base@sha256:" + "8" * 64
            self.assertTrue(qualifies(record, "xcode"))
            record["xcodeFlavor"] = "slim"
            self.assertFalse(qualifies(record, "xcode"))
            record["runtime"]["checks"] += ["spotlight-1", "spotlight-2"]
            uuids = [str(uuid.uuid4()) for _ in range(3)]
            uuids[1] = record["runtime"]["stoppedPrivacy"]["dataVolumeUUID"].lower()
            paths = ["/", "/System/Volumes/Data", "/System/Volumes/Preboot"]
            volumes = [{"mountPoint": path, "device": f"disk2s{i+1}", "volumeUUID": uid,
                        "status": "Indexing disabled."} for i, (path, uid) in enumerate(zip(paths, uuids))]
            record["spotlightConstruction"] = {"operation": "disable", "build": build,
                "bootSession": str(uuid.uuid4()), "volumes": volumes}
            record["runtime"]["spotlightBoots"] = [{"operation": "verify", "build": build,
                "bootSession": sess, "volumes": copy.deepcopy(volumes)} for sess in sessions]
            self.assertTrue(qualifies(record, "xcode"))
            for key, value in (("status", "Error: unknown indexing state."), ("volumeUUID", str(uuid.uuid4()))):
                bad = copy.deepcopy(record)
                bad["runtime"]["spotlightBoots"][1]["volumes"][1][key] = value
                self.assertFalse(qualifies(bad, "xcode"))
            bad = copy.deepcopy(record)
            bad["runtime"]["spotlightBoots"][1]["bootSession"] = sessions[0]
            self.assertFalse(qualifies(bad, "xcode"))

        upgraded = copy.deepcopy(record)
        upgraded["target"] = {"version": "26.7.5", "build": "25G450"}
        upgraded["construction"] = {"target": upgraded["target"], "baseSecurityProfile": profile,
            "stage": "native-upgrade", "method": "installer", "vmStarted": True, "finalStopped": True,
            "parentUnchanged": True, "preservedBaseTools": True,
            "parentReference": "ghcr.io/minimillionaire/macos-tahoe-base@sha256:" + "8" * 64,
            "parentConfigurationSHA256": "9" * 64, "certificateTrustSHA256": "a" * 64}
        self.assertTrue(qualifies(upgraded))
        for key, value in (("parentUnchanged", False), ("preservedBaseTools", False), ("vmStarted", False),
                           ("parentConfigurationSHA256", None), ("certificateTrustSHA256", None)):
            bad = copy.deepcopy(upgraded)
            bad["construction"][key] = value
            self.assertFalse(qualifies(bad))

        software = copy.deepcopy(upgraded)
        software["construction"].update(stage="native-software-layer", method="accepted-software-layer",
            parentReference="ghcr.io/minimillionaire/macos-tahoe-vanilla@sha256:" + "7" * 64,
            softwareParentReference=upgraded["construction"]["parentReference"], softwareParentUnchanged=True,
            systemParentConfigurationSHA256="1" * 64, softwareParentConfigurationSHA256="2" * 64,
            softwareInstallationSHA256="3" * 64, softwareConfigurationSHA256="4" * 64)
        self.assertTrue(qualifies(software))
        for key, value in (("softwareParentUnchanged", False), ("softwareInstallationSHA256", None),
                           ("parentReference", upgraded["construction"]["parentReference"])):
            bad = copy.deepcopy(software)
            bad["construction"][key] = value
            self.assertFalse(qualifies(bad))

        for version, build in (("27.3", "26C62"), ("27.3.1", "26C91"), ("27.4", "26D5036g")):
            native = copy.deepcopy(record)
            native["target"] = {"version": version, "build": build}
            native["constructionVMStarted"] = False
            native["construction"].update(target=native["target"], vmStarted=False,
                                           buildJournalSHA256="7" * 64, recipeSHA256="8" * 64)
            native["construction"].pop("source")
            native["construction"].pop("certificateInputsSHA256")
            for boot in native["runtime"]["certificateBoots"]:
                boot.update(appleRoots=147, rootCount=180)
            self.assertTrue(qualifies(native))
            wrong = copy.deepcopy(native)
            wrong["constructionVMStarted"] = True
            self.assertFalse(qualifies(wrong))
            wrong = copy.deepcopy(native)
            wrong["construction"]["vmStarted"] = True
            self.assertFalse(qualifies(wrong))
            for key, value in (("sipEnabled", False), ("sshProbeScreenRecordingAllowed", True)):
                wrong = copy.deepcopy(native)
                wrong["runtime"]["securityBoots"][1][key] = value
                self.assertFalse(qualifies(wrong))

        slim = copy.deepcopy(record)
        slim["target"] = {"version": "27.3", "build": "26C62"}
        slim["parentReference"] = "ghcr.io/minimillionaire/macos-golden-gate-base@sha256:" + "8" * 64
        slim["guestSecurityProfile"] = slim["runtime"]["securityProfile"] = "sip-disabled-no-screen-recording"
        slim["runtime"]["checks"] += ["system-policy-boot-1", "system-policy-boot-2",
                                      "control-intents-boot-1", "control-intents-boot-2"]
        for item in [slim["spotlightConstruction"], *slim["runtime"]["spotlightBoots"]]:
            item["build"] = "26C62"
        slim["runtime"]["servicePolicyBoots"] = [dict(bootSession=session, configuredServices=103, disabledTargets=105) for session in sessions]
        for item in slim["runtime"]["certificateBoots"]:
            item.update(appleRoots=147, rootCount=180)
        self.assertFalse(qualifies(slim, "xcode"))
        for item in slim["runtime"]["securityBoots"]:
            item["sipEnabled"] = False
        self.assertTrue(qualifies(slim, "xcode"))
        for boot in range(2):
            wrong = copy.deepcopy(slim)
            wrong["runtime"]["securityBoots"][boot]["sipEnabled"] = True
            self.assertFalse(qualifies(wrong, "xcode"))
            wrong["runtime"]["securityBoots"][boot].update(sipEnabled=False, authenticatedRootEnabled=False)
            self.assertFalse(qualifies(wrong, "xcode"))
        for key, value in (("configuredServices", 102), ("disabledTargets", 104), ("bootSession", sessions[0])):
            wrong = copy.deepcopy(slim)
            wrong["runtime"]["servicePolicyBoots"][1][key] = value
            self.assertFalse(qualifies(wrong, "xcode"))
        beta = copy.deepcopy(slim)
        beta["target"] = {"version": "27.4", "build": "26D5036g"}
        for item in [beta["spotlightConstruction"], *beta["runtime"]["spotlightBoots"]]:
            item["build"] = "26D5036g"
        self.assertTrue(qualifies(beta, "xcode"))
        beta["runtime"]["securityBoots"][1]["authenticatedRootEnabled"] = False
        self.assertFalse(qualifies(beta, "xcode"))
        slim["xcodeFlavor"] = "full"
        self.assertFalse(qualifies(slim, "xcode"))

    def test_legacy_evidence_cannot_qualify_either_stock_target(self):
        for version, (build, _, _) in migration.TARGETS.items():
            profile = json.loads((ROOT / "config/miso" / version / "profile.json").read_bytes())
            self.assertEqual(profile["target"]["build"], build)
            data = {"target": profile["target"], "runtime": {"checks": ["tcc", "safari", "accessibility-layout"]}}
            result = subprocess.run(["jq", "-e", "--arg", "variant", "base", "-f",
                                     str(ROOT / "ci/acceptance/two-boot.jq")], input=json.dumps(data),
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 1, result.stderr)


if __name__ == "__main__":
    unittest.main()
