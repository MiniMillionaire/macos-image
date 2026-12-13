import contextlib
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
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci/construction/bottle-layer"))

import package_layer
from create import publish_directory
from approve_source import Rejected, check_exclusions, checked_json, plan
from software_volume import Volume
from source_inventory import CONFIGS, PREFIX, check_row, check_tree, link_semantics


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
