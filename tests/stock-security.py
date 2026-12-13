#!/usr/bin/env python3
import importlib.util
import json
import plistlib
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


privacy = load("privacy", "ci/acceptance/stock-privacy.py")
migration = load("migration", "ci/stock-policy-migration.py")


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
