#!/usr/bin/env python3
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci/acceptance"))
import stock_ca as ca


class CertificateInputs(unittest.TestCase):
    def prepare(self, directory, version):
        config = ROOT / "config/miso" / version
        target = ca.load(config / "profile.json")["target"]
        snapshot = ca.load(config / "trust-snapshot.json")
        original = copy.deepcopy(snapshot)
        changed = sorted(ca.APPLE_PATHS)
        for row in original["files"]:
            if row["path"] in changed:
                row["sha256"] = "a" * 64
        pins = ca.profile_pins(config)
        classification = "trust-classification.json"
        snapshot_file = "trust-snapshot.json"
        plan_file = "plans/certificates.json"

        def save(name, doc):
            path = directory / name
            path.write_text(json.dumps(doc) + "\n")
            return ca.trust.digest(path.read_bytes())

        save("original-" + snapshot_file, original)
        for prefix, snap, cat in (("original", directory / ("original-" + snapshot_file), "0" * 64),
                                  ("effective", config / snapshot_file, pins["profileSnapshotSHA256"])):
            current = directory / (prefix + "-" + classification)
            current.write_bytes(subprocess.check_output(
                ["jq", "--arg", "hash", cat, ".snapshot_sha256 = $hash", str(config / classification)]))
            plan = {"target": target, "snapshot": ca.item(snap, snapshot_file),
                    "classification": ca.item(current, classification), "schemaVersion": 1}
            plan_path = directory / (prefix + "-certificates-plan.json")
            pins[prefix + "PlanSHA256"] = save(plan_path.name, plan)
            recipe = {"target": target, "steps": [{"stage": "certificates",
                      "files": {"plan": ca.item(plan_path, plan_file)}}]}
            pins[prefix + "RecipeSHA256"] = save(prefix + "-recipe.json", recipe)
        pins.update(schemaVersion=1, target=target, detachedSnapshotVerified=True,
                    verifiedSnapshotSHA256=pins["profileSnapshotSHA256"], changedSnapshotPaths=changed,
                    verifiedSnapshotFiles=len(snapshot["files"]),
                    effectiveClassificationSHA256=ca.trust.digest(current.read_bytes()))
        construction = {"target": target, "source": {"recipeSHA256": pins["originalRecipeSHA256"]},
                        "certificateInputsSHA256": save("certificate-inputs.json", pins)}
        return config, construction, save

    def test_only_bound_certificate_inputs_can_change(self):
        for version in ("26.6", "26.6.1"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as temp:
                directory = Path(temp)
                config, construction, save = self.prepare(directory, version)
                binding, _, _, count = ca.validate_inputs(directory, config, construction)
                self.assertEqual(count, binding["verifiedSnapshotFiles"])
                old_construction = copy.deepcopy(construction)
                construction["source"]["recipeSHA256"] = "0" * 64
                with self.assertRaisesRegex(ValueError, "lineage"):
                    ca.validate_inputs(directory, config, construction)
                recipe = ca.load(directory / "effective-recipe.json")
                recipe["username"] = "unexpected"
                binding["effectiveRecipeSHA256"] = save("effective-recipe.json", recipe)
                old_construction["certificateInputsSHA256"] = save("certificate-inputs.json", binding)
                with self.assertRaisesRegex(ValueError, "Unrelated recipe"):
                    ca.validate_inputs(directory, config, old_construction)

    def test_proof_cannot_substitute_a_different_same_size_root_set(self):
        config = ROOT / "config/miso/26.6"
        pins = ca.profile_pins(config)
        boot = {"classificationSHA256": pins["profileClassificationSHA256"],
                "fingerprintsSHA256": ca.trust.ROOT_SET_SHA256}
        record = {"certificateTrust": dict(pins), "runtime": {"certificateBoots": [dict(boot), dict(boot)]}}
        ca.check_accepted(record, config)
        record["runtime"]["certificateBoots"][1]["fingerprintsSHA256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Cold-boot"):
            ca.check_accepted(record, config)
        with self.assertRaisesRegex(ValueError, "profile"):
            ca.check_accepted(record, ROOT / "config/miso/26.6.1")

    def test_golden_gate_rejects_tahoe_roots_even_with_matching_profile_hashes(self):
        for version in ("27.3", "27.3.1", "27.4-beta1"):
            with self.subTest(version=version):
                config = ROOT / "config/miso" / version
                pins = ca.profile_pins(config)
                target = ca.load(config / "trust-classification.json")["target"]
                boot = {"classificationSHA256": pins["profileClassificationSHA256"],
                        "fingerprintsSHA256": ca.trust.expected_root_set(target)}
                record = {"certificateTrust": pins, "runtime": {"certificateBoots": [dict(boot), dict(boot)]}}
                ca.check_accepted(record, config)
                record["runtime"]["certificateBoots"][1]["fingerprintsSHA256"] = ca.trust.ROOT_SET_SHA256
                with self.assertRaisesRegex(ValueError, "Cold-boot"):
                    ca.check_accepted(record, config)

    def test_evidence_must_be_a_regular_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "source.json"
            path.symlink_to("missing.json")
            with self.assertRaisesRegex(ValueError, "Invalid source.json"):
                ca.item(path, "source.json")


if __name__ == "__main__":
    unittest.main()
