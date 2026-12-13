import hashlib
import json
import runpy
import tempfile
import unittest
from pathlib import Path


helper = runpy.run_path(str(Path(__file__).resolve().parents[1] / "ci/published-parent.py"))
derive = helper["derive"]
record = helper["record"]
TART = helper["TART"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


class PublishedParentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.original = self.root / "construction.json"
        self.oci = self.root / "oci.json"
        self.disk = self.root / "disk.img"
        self.disk.write_bytes(b"abcd1234")
        layers, exported = [], []
        for name, data, kind in (("config.json", b"config", "config"), ("nvram.bin", b"nvram", "nvram")):
            (self.root / name).write_bytes(data)
            layers.append({"mediaType": TART + kind + ".v1", "size": len(data), "digest": "sha256:" + sha(data)})
            exported.append(record(name, len(data), sha(data)))
        for index, data in enumerate((b"abcd", b"1234"), start=1):
            layers.insert(index, {"mediaType": TART + "disk.v2", "annotations": {
                helper["RAW_SIZE"]: "4", helper["RAW_DIGEST"]: "sha256:" + sha(data)}})
        self.registry = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                         "annotations": {helper["DISK_SIZE"]: "8"}, "layers": layers}
        disk = record("disk.img", 16, sha(b"some original OS"))
        target = {"version": "26.6", "build": "25G72"}
        original = {"files": [disk, record("aux.bin", 5, sha(b"nvram"))], "target": target,
                    "construction_vm_started": False, "runtime_verified": False}
        self.original.write_text(json.dumps(original))
        contents = self.original.read_bytes()
        self.export = {"sourceManifest": record("manifest.json", len(contents), sha(contents)),
                       "target": target, "vmStarted": False, "files": [*exported, disk]}
        self.shrink = {"version": 1, "afterBytes": 8, "beforeBytes": 16}
        self.publication = {"target": target, "uploaded": True, "vmStarted": False, "runtimeVerified": False,
                            "diskShrink": self.shrink.copy()}
        self.save()

    def save(self):
        self.oci.write_text(json.dumps(self.registry))
        self.ref = "registry.example/vanilla@sha256:" + sha(self.oci.read_bytes())
        self.publication["reference"] = self.ref
        for name, obj in (("publication", self.publication), ("export", self.export), ("disk-shrink", self.shrink)):
            (self.root / (name + ".json")).write_text(json.dumps(obj))

    def verify(self):
        return derive(self.root, self.original, self.root, self.oci, self.ref)

    def test_published_disk(self):
        output = self.verify()
        self.assertEqual(output["files"][0], record("disk.img", 8, sha(b"abcd1234")))
        self.assertEqual(output["published_disk"]["source_manifest_sha256"], sha(self.original.read_bytes()))
        self.assertEqual(json.loads(self.original.read_text())["files"][0]["bytes"], 16)

    def test_wrong_manifest_digest(self):
        self.oci.write_bytes(self.oci.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "OCI manifest digest"):
            self.verify()

    def test_reordered_disk_contents(self):
        self.disk.write_bytes(b"1234abcd")
        with self.assertRaisesRegex(ValueError, "layer 0"):
            self.verify()

    def test_trailing_disk_contents(self):
        self.disk.write_bytes(b"abcd1234x")
        with self.assertRaisesRegex(ValueError, "length"):
            self.verify()

    def test_changed_nvram(self):
        (self.root / "nvram.bin").write_bytes(b"NVRAM")
        with self.assertRaisesRegex(ValueError, "nvram.bin"):
            self.verify()

    def test_wrong_pre_shrink_manifest(self):
        self.original.write_bytes(self.original.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "construction manifest"):
            self.verify()

    def test_unrelated_export(self):
        self.export["target"] = {"build": "other"}
        self.save()
        with self.assertRaisesRegex(ValueError, "published parent"):
            self.verify()

    def test_wrong_shrink(self):
        self.shrink["beforeBytes"] = 18
        self.save()
        with self.assertRaisesRegex(ValueError, "provenance"):
            self.verify()

    def test_already_booted(self):
        self.publication["vmStarted"] = True
        self.save()
        with self.assertRaisesRegex(ValueError, "offline image"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
