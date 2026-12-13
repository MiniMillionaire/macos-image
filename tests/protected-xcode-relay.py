import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("relay", ROOT / "ci/plan-protected-xcode.py")
relay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay)
REPO = "ghcr.io/minimillionaire/macos-tahoe"
POLICY = "stock-protections-no-screen-recording"
DIGEST = {"26.6": "sha256:" + "a" * 64, "26.6.1": "sha256:" + "b" * 64}


def fixture(version, package):
    tag = version if package == "base" else f"{version}-xcode27.2"
    values = {"version": version, "build": {"26.6": "25G72", "26.6.1": "25G76"}[version],
              "base-security-profile": POLICY, "variant": "base", "publication-tag": tag}
    if package != "base":
        values.update({"variant": "xcode", "parent": REPO + "-base@" + DIGEST[version],
                       "xcode-flavor": "full" if package == "xcode" else "slim",
                       "xcode-version": "27.2", "xcode-build": "27B52"})
    return (f"{REPO}-{package}", tag), (f"{REPO}-{package}@{DIGEST[version]}",
                                         {"dev.macos-image." + k: v for k, v in values.items()})


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.tags = dict(fixture(v, "base") for v in DIGEST)
        self.seen = []

    def plan(self):
        return relay.plan(None, lambda repo, tag: self.tags.get((repo, tag)),
                          lambda config, ref, pubs: self.seen.append(ref))

    def test_waits_for_both_publications(self):
        del self.tags[(REPO + "-base", "26.6.1")]
        self.assertEqual(self.plan(), [])

    def test_uses_both_pinned_parents(self):
        rows = self.plan()
        self.assertEqual([(r["profile"], r["flavor"], r["digest"]) for r in rows],
                         [(v, f, DIGEST[v]) for v in DIGEST for f in ("full", "slim")])
        self.assertEqual(self.seen, [REPO + "-base@" + d for d in DIGEST.values()])

    def test_skips_only_matching_publications(self):
        for v in DIGEST:
            self.tags.update([fixture(v, "xcode"), fixture(v, "slim-xcode")])
        self.assertEqual(self.plan(), [])
        del self.tags[(REPO + "-slim-xcode", "26.6.1-xcode27.2")]
        self.assertEqual([("26.6.1", "slim")], [(r["profile"], r["flavor"]) for r in self.plan()])

    def test_rejects_retagged_child_or_wrong_base(self):
        child, record = fixture("26.6", "xcode")
        record[1]["dev.macos-image.parent"] = REPO + "-base@" + DIGEST["26.6.1"]
        self.tags[child] = record
        with self.assertRaisesRegex(ValueError, "identity or parent"):
            self.plan()
        del self.tags[child]
        self.tags[(REPO + "-base", "26.6")][1]["dev.macos-image.base-security-profile"] = "legacy"
        with self.assertRaisesRegex(ValueError, "identity or parent"):
            self.plan()

    def test_missing_or_invalid_cold_receipt(self):
        config = ROOT / "config/miso/26.6"
        reference = REPO + "-base@" + DIGEST["26.6"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "No matching"):
                relay.accepted_base(config, reference, root)
            sha = "c" * 64
            item = root / f"protected-26.6-base-{sha}"
            item.mkdir()
            accepted = {"target": {"version": "26.6", "build": "25G72"}, "variant": "base",
                        "constructionSHA256": sha, "reviewAccepted": True}
            (item / "acceptance.json").write_text(json.dumps(accepted))
            (item / "publication.json").write_text(json.dumps({"reference": reference, "status": "published",
                "tag": "26.6", "anonymousManifestVerified": True, "anonymousConfigVerified": True, "acceptance": accepted}))
            with self.assertRaises(subprocess.CalledProcessError):
                relay.accepted_base(config, reference, root)

    def test_matrix_workspaces_are_independent(self):
        env = dict(os.environ, IMAGE_RELEASE="true", TARGET_VARIANT="xcode", GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="2",
                   RUNNER_TEMP="/tmp", IMAGE_STORAGE_DIRECTORY="")
        work = set()
        command = 'source "$1" && image_storage_paths && echo "$IMAGE_RELEASE_WORKSPACE"'
        for version in DIGEST:
            for flavor in ("full", "slim"):
                slot = f"{version}-{flavor}"
                e = dict(env, IMAGE_PROFILE=version, XCODE_FLAVOR=flavor, RELEASE_SLOT=slot)
                path = subprocess.check_output(["bash", "-c", command, "bash", ROOT / "ci/image-storage.sh"], text=True, env=e).strip()
                self.assertTrue(path.endswith("/123-" + slot))
                work.add(path)
        self.assertEqual(len(work), 4)
        e = dict(env, IMAGE_PROFILE="26.6", XCODE_FLAVOR="full", RELEASE_SLOT="26.6.1-full")
        self.assertNotEqual(subprocess.run(["bash", "-c", command, "bash", ROOT / "ci/image-storage.sh"], env=e).returncode, 0)


if __name__ == "__main__":
    unittest.main()
