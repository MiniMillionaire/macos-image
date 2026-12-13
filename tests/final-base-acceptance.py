#!/usr/bin/env python3
import importlib.util
import plistlib
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("base", ROOT/"ci/acceptance/final-base.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
spec = importlib.util.spec_from_file_location("backup", ROOT/"ci/acceptance/helpers/time-machine-state.py")
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


class FinalBaseTest(unittest.TestCase):
    def test_only_an_exact_application_attempt_can_select_the_registered_source(self):
        self.assertEqual(base.source_key({"source": {"applicationRun": "123-4"}}), (123, 4))
        for invalid in ["123", "001-1", "0-2", "123-0", "123-1/moved", "../123-1"]:
            with self.assertRaises(ValueError):
                base.source_key({"source": {"applicationRun": invalid}})

    def test_denied_destination_read_cannot_qualify_as_unconfigured(self):
        def reply(code, out=b"", err=b""):
            return subprocess.CompletedProcess([], code, out, err)
        empty = reply(0, out=plistlib.dumps({}))
        plain = reply(0, out=b"tmutil: No destinations configured.\n")
        self.assertEqual(backup.destinations(empty, plain), 0)
        for xml, text in ((reply(1, err=b"not permitted"), plain), (empty, reply(1, err=b"not permitted")),
                          (reply(0, out=plistlib.dumps({"disk": 1})), plain)):
            with self.assertRaises(ValueError):
                backup.destinations(xml, text)


if __name__ == "__main__":
    unittest.main()
