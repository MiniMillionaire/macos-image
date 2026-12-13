#!/usr/bin/env python3
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


class PolicyCopyTest(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / "ci/copy-policy-image.py"

    def test_sparse_changes_and_source_constraints(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp).resolve()
            source = directory / "source"
            copy = directory / "copy"
            source.write_bytes(b"x" * (1024 * 1024) + b"new")
            copy.write_bytes(b"x" * (1024 * 1024) + b"old")
            result = json.loads(subprocess.check_output(["python3", self.script, source, copy]))
            self.assertEqual(result["writtenBytes"], 3)
            self.assertEqual(hashlib.sha256(copy.read_bytes()).hexdigest(), result["sha256"])
            self.assertEqual(source.read_bytes(), copy.read_bytes())
            link = directory / "link"
            link.symlink_to(copy)
            for invalid in (source, link):
                self.assertNotEqual(subprocess.run(["python3", self.script, source, invalid],
                                                  stderr=subprocess.DEVNULL).returncode, 0)


if __name__ == "__main__":
    unittest.main()
