import json
import importlib.util
import plistlib
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci/construction/finalize-applications"))
import finish
import guest
import certificates
helper = Path(__file__).resolve().parents[1] / "ci/acceptance/helpers/time-machine-state.py"
spec = importlib.util.spec_from_file_location("time_machine_state", helper)
time_machine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(time_machine)


class FinalBaseTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name).resolve()
        self.session = str(uuid.uuid4())
        self.target = {"version":"26.6","build":"25G72"}
        self.prepared = {"source":{"applicationCheckpointSHA256":"a"*64},"target":self.target}
        (self.path / "boot-session").write_text(self.session)
        prev = None
        for stage in finish.STAGES:
            doc = {"stage":stage,"target":self.target,"bootSession":self.session}
            if stage == "security":
                doc.update(baseSecurityProfile=finish.PROFILE,sipEnabled=True,authenticatedRootEnabled=True,
                           screenRecordingPregrantApplied=False,timeMachineAutoBackup=False,
                           sourceApplicationCheckpointSHA256="a"*64)
            else:
                doc["priorStageSHA256"] = prev
            p = self.path / (stage + ".json")
            p.write_text(json.dumps(doc))
            prev = finish.file_hash(p)

    def test_reviewed_predecessor_requires_both_exact_implementations_and_the_original_revision(self):
        approved = json.loads((finish.HERE / "reviewed-predecessor.json").read_text())
        proof = dict(revision=approved["revision"], implementationSHA256=approved["implementationSHA256"])
        current = approved["compatibleImplementationSHA256"]
        with patch.object(finish, "implementation", side_effect=[current, proof["implementationSHA256"]]), \
                patch.object(finish.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
            self.assertTrue(finish.retained_implementation(proof))
        with patch.object(finish, "implementation", return_value=current):
            self.assertFalse(finish.retained_implementation(dict(proof, revision="0" * 40)))
            self.assertFalse(finish.retained_implementation(dict(proof, implementationSHA256="0" * 64)))
        with patch.object(finish, "implementation", return_value="0" * 64):
            self.assertFalse(finish.retained_implementation(proof))
        with patch.object(finish, "implementation", side_effect=[current, "0" * 64]), \
                patch.object(finish.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
            self.assertFalse(finish.retained_implementation(proof))
        with patch.object(finish, "implementation", return_value=current), \
                patch.object(finish.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
            self.assertFalse(finish.retained_implementation(proof))

    def test_keeps_one_boot_and_all_stage_hashes(self):
        session, hashes = finish.verify(self.path, self.prepared)
        self.assertEqual(session, self.session)
        self.assertEqual(list(hashes), list(finish.STAGES))

    def test_rejects_stale_or_reordered_evidence(self):
        p = self.path / "certificates.json"
        doc = json.loads(p.read_text())
        for key, value in [("priorStageSHA256","0"*64),("bootSession",str(uuid.uuid4()))]:
            p.write_text(json.dumps(dict(doc, **{key:value})))
            with self.assertRaises(ValueError):
                finish.verify(self.path, self.prepared)

    def test_requires_stock_protections(self):
        with patch.object(guest,"text",side_effect=["System Integrity Protection status: enabled.","Authenticated Root status: enabled"]):
            guest.protections()
        for status in ("System Integrity Protection status: disabled.", "System Integrity Protection status: unknown (Custom Configuration)."):
            with patch.object(guest,"text",side_effect=[status,"Authenticated Root status: enabled"]), self.assertRaises(ValueError):
                guest.protections()
        with patch.object(guest,"text",side_effect=["System Integrity Protection status: enabled.","Authenticated Root status: disabled"]), self.assertRaises(ValueError):
            guest.protections()

    def test_empty_or_changed_project_policy(self):
        doc = dict(target=self.target, dataVolumeUUID=self.session, readonlyVerified=True, otherPolicyPreserved=True,
                   projectScreenRecordingGrantRemoved=False, priorProjectGrantAbsent=True, beforeSHA256=None, afterSHA256=None)
        self.assertTrue(guest.verified_migration(doc, self.target))
        self.assertFalse(guest.verified_migration(dict(doc, priorProjectGrantAbsent=False), self.target))
        self.assertFalse(guest.verified_migration(dict(doc, afterSHA256="5"*64), self.target))
        changed = dict(doc, projectScreenRecordingGrantRemoved=True, priorProjectGrantAbsent=False,
                       beforeSHA256="a"*64, afterSHA256="b"*64)
        self.assertTrue(guest.verified_migration(changed, self.target))
        self.assertFalse(guest.verified_migration(dict(changed, readonlyVerified=False), self.target))

    def test_apple_unconfigured_destination_output(self):
        empty = subprocess.CompletedProcess([], 0, plistlib.dumps({}), b"")
        no_destination = subprocess.CompletedProcess([], 0, b"tmutil: No destinations configured.\n", b"")
        self.assertEqual(time_machine.destinations(empty, no_destination), 0)
        idle = subprocess.CompletedProcess([], 0, plistlib.dumps({"Running":False}), b"")
        time_machine.inactive(idle)
        for bad in (subprocess.CompletedProcess([], 1, b"", b"Not permitted"),
                    subprocess.CompletedProcess([], 0, b"", b"")):
            with self.assertRaises(ValueError):
                time_machine.destinations(empty, bad)
        with self.assertRaises(ValueError):
            time_machine.inactive(subprocess.CompletedProcess([], 0, plistlib.dumps({"Running": True}), b""))

    def test_certificates_accept_only_the_two_public_apple_containers(self):
        target = {"product_version":"26.6","product_build":"25G72"}
        a = {"target":target,"files":[{"path":k,"bytes":10,"sha256":"a"*64} for k in sorted(certificates.CONTAINERS)]}
        b = {"target":target,"files":[dict(r,sha256="b"*64) for r in a["files"]]}
        profile = {"target":target,"selected_count":1,"entries":[{"sha256":certificates.EXPIRED_ROOT,"included":True}]}
        old = dict(profile,snapshot_sha256="9"*64)
        updated = dict(profile,selected_count=0,entries=[{"sha256":certificates.EXPIRED_ROOT,"excluded":"expired or invalid at classification time"}])
        self.assertEqual(certificates.qualify(a,b,old,updated,self.target), sorted(certificates.CONTAINERS))
        with self.assertRaises(ValueError):
            certificates.qualify(a,dict(b,files=[a["files"][0],b["files"][1]]),old,updated,self.target)
        with self.assertRaises(ValueError):
            certificates.qualify(a,b,old,dict(updated,entries=[{"sha256":"d"*64,"included":True}]),self.target)

    def test_rejects_pregrants(self):
        p = self.path / "security.json"
        doc = json.loads(p.read_text())
        doc["screenRecordingPregrantApplied"] = True
        p.write_text(json.dumps(doc))
        with self.assertRaises(ValueError):
            finish.verify(self.path, self.prepared)


if __name__ == "__main__":
    unittest.main()
