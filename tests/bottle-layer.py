import contextlib
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import plistlib
from types import SimpleNamespace
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import io
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci/construction/bottle-layer"))

import package_layer
import carrier_stage
import factory_vm
from create import publish_directory
from approve_source import Rejected, check_exclusions, checked_json, plan
from software_volume import Volume
from source_inventory import CONFIGS, PREFIX, check_row, check_tree, link_semantics


class PublicKeyProbeTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "APFS clonefile")
    def test_probe_is_an_exclusive_independent_clone(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            disk, probe = root/"disk.img", root/"probe.img"
            disk.write_bytes(b"guest")
            factory_vm.clone_probe(disk, probe)
            self.assertFalse(disk.samefile(probe))
            probe.write_bytes(b"probe")
            self.assertEqual(disk.read_bytes(), b"guest")
            with self.assertRaises(FileExistsError):
                factory_vm.clone_probe(disk, probe)
            self.assertEqual(probe.read_bytes(), b"probe")


class AttachedDataTests(unittest.TestCase):
    def setUp(self):
        self.uuid = "2B7AE248-C93A-49BF-B738-4CABDA4D45BB"
        self.members = [{"dev-entry":"/dev/disk9s2","content-hint":"7C3457EF-0000-11AA-AA11-00306543ECAC"},
                        {"dev-entry":"/dev/disk11"},{"dev-entry":"/dev/disk11s1","mount-point":"/Volumes/System"},
                        {"dev-entry":"/dev/disk11s2","mount-point":"/Volumes/Data"}]
        self.container = {"ContainerReference":"disk11","PhysicalStores":[{"DeviceIdentifier":"disk9s2"}],
                          "Volumes":[{"DeviceIdentifier":"disk11s1","Roles":["System"]},
                                     {"DeviceIdentifier":"disk11s2","Roles":["Data"],"APFSVolumeUUID":self.uuid}]}

    def test_only_data_on_owned_physical_store(self):
        other = dict(self.container, PhysicalStores=[{"DeviceIdentifier":"disk42s2"}])
        value = factory_vm.attached_data(self.members, "/dev/disk9", [other,self.container])
        self.assertEqual(value, ("/dev/disk11s2",Path("/Volumes/Data"),self.uuid.lower()))
        for members, containers in ((self.members,[other]), (self.members,[self.container,self.container]),
                                    (self.members[:-1],[self.container]),
                                    (self.members+[self.members[-1]],[self.container]),
                                    (self.members,[dict(self.container,Volumes=self.container["Volumes"]*2)])):
            with self.subTest(members=members,containers=containers), self.assertRaises(ValueError):
                factory_vm.attached_data(members, "/dev/disk9", containers)

    def test_exclusive_public_ssh_file(self):
        entry = Path(factory_vm.__file__).with_name("guest-public-key.py")
        spec = importlib.util.spec_from_file_location("trusted_disk_public_key",entry)
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        scope = mock.Mock()
        scope.regular.return_value = io.BytesIO(b"ssh-ed25519 ZWQ= test\n")
        self.assertEqual(reader.public_key(scope), b"miso-bootstrap-fixture ssh-ed25519 ZWQ=\n")
        scope.regular.assert_called_once_with("private/etc/ssh/ssh_host_ed25519_key.pub")
        scope.regular.side_effect = FileNotFoundError
        self.assertIsNone(reader.public_key(scope))
        scope.regular.side_effect = None
        for bad in (b"ssh-rsa ZWQ=",b"ssh-ed25519 !",b"a"*4097):
            with self.subTest(bad=bad[:8]), self.assertRaises(ValueError):
                scope.regular.return_value = io.BytesIO(bad)
                reader.public_key(scope)


def row(path, kind="file"):
    return {"path": path, "kind": kind, "uid": os.getuid(), "gid": os.getgid(), "mode": 0o644,
            "flags": 0, "mtime_ns": 1700000000123456789, "xattrs": {}, "aclSHA256": None}


def materialize(rows, root):
    for metadata, content in rows:
        path = root / metadata["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(metadata["mode"])
        os.utime(path, ns=(metadata["mtime_ns"], metadata["mtime_ns"]))


class LocalSource:
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDONLY)
        self.dev = path.stat().st_dev

    @contextlib.contextmanager
    def directory(self, path):
        fd = os.open(self.path / path, os.O_DIRECTORY)
        try:
            yield fd
        finally:
            os.close(fd)


class SourceQualification(unittest.TestCase):
    def test_receipt_and_new_sensitive_paths_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "receipt.json"
            source.write_bytes(b'{"phase":"bottles"}')
            with self.assertRaisesRegex(ValueError, "digest"):
                checked_json(source, "a" * 64)
            with self.assertRaisesRegex(ValueError, "mount"):
                Volume(Path(temporary).resolve())
        with self.assertRaises(Rejected) as failure:
            check_exclusions(set(), {("a"*64, "file")}, [], {"payloads":[]})
        self.assertEqual(failure.exception.items, [{"change":"added", "kind":"file", "pathSHA256":"a"*64}])
        for invalid in ("Users/admin/.ssh/id_rsa", "opt/homebrew/../bad", "opt/homebrew/pkg/.env"):
            with self.assertRaises(ValueError):
                check_row(dict(row(invalid), bytes=0, sha256="0"*64))

    def test_plan_uses_verified_bootstrap_configuration(self):
        p = sorted(CONFIGS)[0]
        original = dict(row(p), bytes=3, sha256="f"*64)
        factory = dict(original, bytes=4, sha256="a"*64)
        self.assertEqual(list(plan({p: original}, {p: factory}, {})),
                         [{"path":p, "op":"keep-baseline", "nativeMetadata":original}])

    def test_dangling_hardlink_and_symlink_cycles_rejected(self):
        path = PREFIX + "/x"
        file = dict(row(path), linkCount=2, hardlinkGroup=path, sha256="f"*64, bytes=1)
        with self.assertRaisesRegex(ValueError, "hardlink"):
            check_tree({PREFIX: row(PREFIX, "directory"), path:file})
        left = dict(row(PREFIX + "/a", "symlink"), link="b")
        right = dict(row(PREFIX + "/b", "symlink"), link="a")
        with self.assertRaisesRegex(ValueError, "cycle"):
            link_semantics({x["path"]:x for x in (left, right)})


    def test_parent_components_after_a_symlink_use_its_physical_target(self):
        directory = PREFIX + "/deep/nested"
        alias = dict(row(directory + "/alias", "symlink"), link="../..")
        link = dict(row(directory + "/x", "symlink"), link="alias/../outside")
        with self.assertRaisesRegex(ValueError, "escapes"):
            link_semantics({i["path"]: i for i in (alias, link)})

class FactoryHandoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        entry = Path(__file__).resolve().parents[1] / "ci/construction/bottle-layer/run-stage.py"
        spec = importlib.util.spec_from_file_location("run_bottle_stage", entry)
        cls.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.runner)

    def test_checkpoint_pins_identity_and_both_inputs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = root/"checkpoint"
            folder = result/"02-bootstrap"
            (folder/"bundle").mkdir(parents=True)
            target = {"version":"26.6.1","build":"25G76"}
            recipe = root/"recipe.json"
            recipe.write_text(json.dumps({"target":target}))
            manifest = folder/"bundle/manifest.json"
            inventory = folder/"bootstrap-payload.json"
            manifest.write_text("{}")
            inventory.write_text("[]")
            files = [{"path":str(p.relative_to(result)), "bytes":p.stat().st_size, "sha256":package_layer.file_hash(p)}
                     for p in (manifest,inventory)]
            summary = {"target":target,"bundle":"02-bootstrap/bundle","recipeSHA256":package_layer.file_hash(recipe),
                       "stages":["base-static","base-bootstrap"],"vmStarted":False,"baseComplete":False,
                       "runtimeVerified":False,"checkpoint":{"evidence":files}}
            journal = result/"journal.json"
            journal.write_text(json.dumps({"operation":"base-build-bootstrap","status":"complete","result":summary}))
            def arguments():
                return SimpleNamespace(source_02=None,source_02_sha256=None,bootstrap_inventory=None,bootstrap_inventory_sha256=None,
                                       bootstrap_journal=journal,bootstrap_journal_sha256=package_layer.file_hash(journal),
                                       recipe=recipe,recipe_sha256=package_layer.file_hash(recipe))
            evidence = root/"copy"
            evidence.mkdir()
            args = arguments()
            self.runner.checkpoint_inputs(args,evidence)
            self.assertEqual(args.source_02,manifest.parent)
            self.assertEqual(package_layer.file_hash(args.bootstrap_inventory),files[1]["sha256"])
            inventory.write_text("[0]")
            second = root/"second"
            second.mkdir()
            with self.assertRaisesRegex(ValueError, "digest"):
                self.runner.checkpoint_inputs(arguments(),second)

    def test_protected_handoff_does_not_export_an_unpinned_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = root/"journal.json"
            original.write_text("original bytes")
            destination = root/"exported.json"
            with mock.patch.object(self.runner, "regular_input", side_effect=PermissionError), mock.patch.object(self.runner, "privileged") as privileged:
                with self.assertRaisesRegex(ValueError, "fixed release artifact"):
                    self.runner.copy_evidence(original, destination, "a"*64, root/"somewhere-else")
                privileged.assert_not_called()
                privileged.return_value = SimpleNamespace(stdout=b"deadbeef  input")
                with self.assertRaisesRegex(ValueError, "digest"):
                    self.runner.copy_evidence(original, destination, "a"*64, original)
                self.assertFalse(destination.exists())
                self.assertFalse(any(call.args[0].endswith("install") or call.args[0].endswith("chown") for call in privileged.call_args_list))

    def test_typed_guest_journals_and_independent_postinstalls(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target={"version":"26.6","build":"25G72"}
            selected={"ca-certificates":"2026-01-01","gcc":"16.2","python@3.15":"3.15.2","openssl@4":"4.0.0"}
            selection={"payloads":[{"formula":{"name":name,"version":version,"revision":0}} for name,version in selected.items()]}
            token="a"*64
            policy={"target":target,"pins":{"selection":token},"postInstall":list(selected)}
            boot="3e49ab98-99df-4fad-a1fb-59d78ac6b07b"
            identity={"target":target,"selectionSHA256":token,"bootSession":boot,"installed":selected}
            install=dict(identity,postInstalled=list(selected))
            runtime=dict(identity,probes={"clang":"v","sdk":"SDK","linkage":""})
            for result_name,journal_name,operation,result in (
                ("install-guest","install-journal","guest-base-bottles",install),
                ("verify-runtime","runtime-journal","verify-runtime-bottles",runtime)):
                (root/(result_name+".json")).write_text(json.dumps(result))
                (root/(journal_name+".json")).write_text(json.dumps({"operation":operation,"status":"complete","result":result}))
            (root/"boot-session").write_text(boot)
            (root/"data.plist").write_bytes(plistlib.dumps({"GlobalPermissionsEnabled":True,"VolumeUUID":boot}))
            post={"ca-certificates":{"validatedPublicCertificates":1}, "openssl@4":{"certificateLink":"/opt/homebrew/etc/ca-certificates/cert.pem"},
                  "gcc":{"postInstallOnDarwin":"no-op","compiledAndExecuted":True},"python@3.15":{"venvTest":True,"writableVenvScriptEntries":1}}
            (root/"postinstall.json").write_text(json.dumps(post))
            self.assertEqual(self.runner.guest_evidence(root,selection,policy,True)[2],boot)
            self.assertEqual(self.runner.guest_evidence(root,selection,policy,False)[2],boot)
            (root/"boot-session").write_text("0"+boot[1:])
            with self.assertRaisesRegex(ValueError,"identity"):
                self.runner.guest_evidence(root,selection,policy,False)


@unittest.skipUnless(sys.platform == "darwin", "requires macOS bsdtar")
class AcceptedWorkflowCheckpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        entry = Path(__file__).resolve().parents[1] / "ci/construction/bottle-layer/consume-checkpoint.py"
        spec = importlib.util.spec_from_file_location("consume_bottle_checkpoint", entry)
        cls.consumer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.consumer)

    def setUp(self):
        c = self.consumer
        self.run = {"id":72, "run_attempt":2, "head_sha":"a"*40, "repository":{"full_name":c.REPOSITORY},
                    "head_repository":{"full_name":c.REPOSITORY}, "path":c.WORKFLOW, "head_branch":"main",
                    "event":"workflow_dispatch", "status":"completed", "conclusion":"success",
                    "actor":{"login":"cocoa-xu"}, "triggering_actor":{"login":"cocoa-xu"}}
        self.acceptance = (c.ROOT / "config/miso/26.6/acceptance-vanilla.json").read_bytes()
        parent = json.loads(self.acceptance)
        self.receipt = {"schemaVersion":1, "stage":"base-bootstrap", "target":{"version":"26.6","build":"25G72"},
                        "run":"72-2", "workspace":"runs/72-2/build", "revision":"a"*40, "misoVersion":"0.5.27",
                        "vmStarted":False, "runtimeVerified":False, "baseComplete":False,
                        "parentAcceptanceSHA256":hashlib.sha256(self.acceptance).hexdigest(),
                        "parent":{k:parent[k] for k in ("reference","acceptanceRun","buildCandidate","acceptanceAttempt")},
                        "journal":{"path":"base/journal.json","bytes":100,"sha256":"b"*64},
                        "recipe":{"path":"recipe.json","bytes":100,"sha256":"c"*64},
                        "carrier":{"path":"builder/share/workspace.sparseimage","work":"work",
                                   "volumeUUID":"315baf95-b1b8-40c4-8cc4-b07020393c1e"}}

    def test_trusted_attempt_and_accepted_parent(self):
        c = self.consumer
        c.check_run(self.run, 72, 2, "cocoa-xu")
        c.check_handoff(self.receipt, self.run, "26.6", self.acceptance)
        for fields in ({"path":"other.yml"}, {"head_branch":"fork"}, {"run_attempt":1}, {"event":"pull_request"},
                       {"conclusion":"failure"}, {"triggering_actor":{"login":"other"}}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                c.check_run(dict(self.run, **fields), 72, 2, "cocoa-xu")
        for fields in ({"run":"72-1"}, {"workspace":"../another"}, {"parentAcceptanceSHA256":"0"*64},
                       {"journal":dict(self.receipt["journal"], path="../outside")}, {"revision":"f"*40},
                       {"target":{"version":"26.6.1","build":"25G76"}}, {"misoVersion":"0.5.26"},
                       {"carrier":dict(self.receipt["carrier"], path="../../other.sparseimage")},
                       {"carrier":dict(self.receipt["carrier"], volumeUUID="invalid")}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                c.check_handoff(dict(self.receipt, **fields), self.run, "26.6", self.acceptance)

    def test_mounted_parent_matches_published_receipt_and_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/"vanilla").mkdir()
            (work/"base").mkdir()
            manifest = work/"vanilla/manifest.json"
            manifest.write_text(json.dumps({"target":self.receipt["target"],"published_disk":{"reference":self.receipt["parent"]["reference"]}}))
            record = {"path":"manifest.json","bytes":manifest.stat().st_size,"sha256":self.consumer.file_hash(manifest)}
            journal = work/"base/journal.json"
            journal.write_text(json.dumps({"result":{"checkpoint":{"vanilla":record}}}))
            checkpoint = dict(self.receipt, importedVanilla=record, journal={"sha256":self.consumer.file_hash(journal)})
            carrier_stage.check_parent(work, checkpoint)
            with self.assertRaisesRegex(ValueError,"published parent"):
                carrier_stage.check_parent(work, dict(checkpoint, parent={"reference":"other"}))

    def test_concurrent_delivery_and_recovery_reuse_verified_work(self):
        c = self.consumer
        source_bytes = json.dumps(self.receipt).encode()
        binding = {"bootstrapCheckpointSHA256":hashlib.sha256(source_bytes).hexdigest(), "bootstrapArtifactID":55}
        with tempfile.TemporaryDirectory() as tmp:
            slot = Path(tmp).resolve()/"bottles"
            started, release = threading.Event(), threading.Event()
            calls = []
            def build(job):
                calls.append(job.name)
                started.set()
                self.assertTrue(release.wait(5))
                (job/"bootstrap-checkpoint.json").write_bytes(source_bytes)
                (job/"share").mkdir()
                image = job/"share/workspace.sparseimage"
                image.write_bytes(b"fixture-carrier")
                (job/"verify-runtime.json").write_text('{"fixture":"cold"}')
                (job/"stopped.json").write_text('{"Running":false}')
                result = {"target":self.receipt["target"], "stage":"base-bottles", "status":"complete", "baseComplete":False,
                          "factoryBootSession":"factory", "coldBootSession":"cold",
                          "runtimeReceiptSHA256":c.file_hash(job/"verify-runtime.json")}
                (job/"stage-result.json").write_text(json.dumps(result))
                (job/"verified-carrier.json").write_text(json.dumps({"carrierStamp":list(c.stamp(image)[1:]),
                                                          "stageResultSHA256":c.file_hash(job/"stage-result.json")}))
            def run(request):
                c.continue_once(slot, request, False, self.receipt, binding, build)
            with ThreadPoolExecutor(2) as pool:
                first = pool.submit(run,"100-1")
                self.assertTrue(started.wait(5))
                duplicate = pool.submit(run,"101-1")
                release.set()
                first.result(); duplicate.result()
            self.assertEqual(calls, ["100-1"])
            marker = slot/"bottle-checkpoint.json"
            saved = marker.read_bytes()
            marker.unlink()
            run("102-1")
            self.assertEqual(marker.read_bytes(), saved)
            self.assertEqual(calls, ["100-1"])
            (slot/"100-1/share/workspace.sparseimage").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError,"changed"):
                run("103-1")
            self.assertEqual(calls, ["100-1"])

    def test_manual_retry_owns_a_separate_workspace(self):
        c = self.consumer
        with tempfile.TemporaryDirectory() as tmp:
            slot = Path(tmp).resolve()/"bottles"
            def failed(job):
                (job/"failure.txt").write_text("fixture failure")
                raise RuntimeError("unfinished fixture")
            with self.assertRaises(RuntimeError):
                c.continue_once(slot, "10-1", False, self.receipt, {}, failed)
            with self.assertRaisesRegex(ValueError, "incomplete"):
                c.continue_once(slot, "11-1", False, self.receipt, {}, failed)
            self.assertFalse((slot/"11-1").exists())
            with self.assertRaises(RuntimeError):
                c.continue_once(slot, "12-1", True, self.receipt, {}, failed)
            self.assertTrue((slot/"10-1/failure.txt").is_file())
            self.assertTrue((slot/"12-1/failure.txt").is_file())

    def test_guest_import_never_escalates_host_file_access(self):
        entry = self.consumer.HERE / "run-stage.py"
        spec = importlib.util.spec_from_file_location("unprivileged_bottle_stage", entry)
        stage = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(stage)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "manifest.json"
            source.write_text("original")
            with mock.patch.object(stage, "regular_input", side_effect=PermissionError), \
                 mock.patch.object(stage, "privileged", side_effect=AssertionError("host root called")):
                with self.assertRaises(PermissionError):
                    stage.copy_evidence(source, root/"out", "0"*64, source, allow_privileged=False)
            fake = {"vmStarted":False,"sourceManifest":{"sha256":"1"*64},
                    "files":[{"path":p,"sha256":"2"*64} for p in ("config.json","disk.img","nvram.bin")]}
            def export(*argv, stdout):
                stdout.write(json.dumps(fake).encode())
            with mock.patch.object(stage, "command", side_effect=export), \
                 mock.patch.object(stage, "privileged", side_effect=AssertionError("host root called")):
                vm, sha = stage.export_disk("miso", root, root/"export", "1"*64, allow_privileged=False)
                self.assertEqual((vm,sha),(root/"export/vm","2"*64))

    def test_exact_remote_archive(self):
        c = self.consumer
        data = json.dumps(self.receipt).encode()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("checkpoint.json", data)
        packed = buffer.getvalue()
        item = {"id":33, "name":"bootstrap-26.6-72-2", "expired":False, "size_in_bytes":len(packed),
                "digest":"sha256:"+hashlib.sha256(packed).hexdigest(), "workflow_run":{"id":72,"head_sha":"a"*40}}
        for fields in ({}, {"expired":True}, {"digest":"sha256:"+"b"*64}, {"workflow_run":{"id":71,"head_sha":"a"*40}}):
            listing = json.dumps({"total_count":1, "artifacts":[dict(item, **fields)]}).encode()
            with self.subTest(fields=fields), mock.patch.object(c, "api", side_effect=[listing, packed]):
                if fields:
                    with self.assertRaises(ValueError):
                        c.checkpoint_bytes(self.run, "26.6")
                else:
                    self.assertEqual(c.checkpoint_bytes(self.run, "26.6"), (data, 33, "26.6"))

        listing = json.dumps({"total_count":1, "artifacts":[item]}).encode()
        empty = b'{"total_count":0,"artifacts":[]}'
        with mock.patch.object(c, "api", side_effect=[listing,empty,packed]):
            self.assertEqual(c.checkpoint_bytes(self.run, "auto"), (data,33,"26.6"))
        second = dict(item, name="bootstrap-26.6.1-72-2")
        with mock.patch.object(c, "api", side_effect=[listing,json.dumps({"total_count":1,"artifacts":[second]}).encode()]):
            with self.assertRaisesRegex(ValueError, "unique"):
                c.checkpoint_bytes(self.run, "auto")


class LayerArchive(unittest.TestCase):
    def test_publish_leaves_another_job_output_intact(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            staged, other = folder / "staged", folder / "other"
            staged.mkdir()
            (staged / "marker").write_text("one")
            other.mkdir()
            with self.assertRaises(FileExistsError):
                publish_directory(staged, other)
            self.assertFalse((other / "marker").exists())
            other.rmdir()
            publish_directory(staged, other)
            self.assertEqual((other / "marker").read_text(), "one")

    def test_two_regular_files_cannot_replace_a_hardlink(self):
        group = PREFIX + "/sample/first"
        second = PREFIX + "/sample/second"
        expected = {k: {"nativeMetadata":dict(row(k), bytes=1, sha256=hashlib.sha256(b"x").hexdigest(),
                                              hardlinkGroup=group, linkCount=2)} for k in (group, second)}
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "archive"
            with tarfile.open(archive, "w") as tar:
                for path, entry in expected.items():
                    native = entry["nativeMetadata"]
                    info = tarfile.TarInfo(path)
                    info.size, info.mode, info.uid, info.gid = 1, native["mode"], native["uid"], native["gid"]
                    info.pax_headers = {"mtime": "1700000000.123456789"}
                    tar.addfile(info, io.BytesIO(b"x"))
            with self.assertRaisesRegex(ValueError, "separate"):
                package_layer.verify_archive(archive, expected)

    def test_freeze_and_verify_source_and_independent_upstream_member(self):
        with tempfile.TemporaryDirectory() as folder:
            temp = Path(folder)
            base = temp / "data"
            qualified = temp / "qualified"
            name = PREFIX + "/bin/program"
            public = b"upstream fixture\n"
            actual = dict(row(name), bytes=4, sha256=hashlib.sha256(b"tool").hexdigest())
            materialize([(actual, b"tool")], base)
            subprocess.run(["/usr/bin/xattr", "-wx", "user.example", "0061ff", base / name], check=True)
            actual["xattrs"]["user.example"] = {"bytes":3,"sha256":hashlib.sha256(b"\x00a\xff").hexdigest()}
            original = "sample/1/share/.npmrc"
            fixture_path = PREFIX + "/Cellar/" + original
            fixture = dict(row(fixture_path), bytes=len(public), sha256=hashlib.sha256(public).hexdigest())
            fixture["uid"] = 503
            materialize([(fixture, public)], qualified / "verified-bottle-files")
            link = PREFIX + "/share/.npmrc"
            target = os.path.relpath(fixture_path, os.path.dirname(link))
            upserts = {name:{"op":"upsert","nativeMetadata":actual},
                       fixture_path:{"op":"upsert","nativeMetadata":fixture,"source":"verifiedBottle","sourceProofType":"bottleMember",
                                     "verifiedBottle":{"member":original,"sha256":fixture["sha256"]}},
                       link:{"op":"upsert","source":"verifiedBottle","sourceProofType":"homebrewPrefixLink",
                             "nativeMetadata":dict(row(link,"symlink"),link=target,mode=0o700), "derivedLinkTo":fixture_path}}
            archive = temp / "software.pax"
            with mock.patch.object(package_layer, "Volume", LocalSource), mock.patch.object(package_layer, "ownership_enabled", return_value=True):
                package_layer.write_archive(base, qualified, upserts, archive)
            package_layer.verify_archive(archive, upserts)
            actual["sha256"] = hashlib.sha256(b"changed").hexdigest()
            with self.assertRaisesRegex(ValueError, "digest"):
                package_layer.verify_archive(archive, upserts)
            self.assertFalse((base / fixture_path).exists())
            self.assertFalse((base / link).exists())


if __name__ == "__main__":
    unittest.main()
