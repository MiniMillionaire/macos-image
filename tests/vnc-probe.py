import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest


class VNCProbeTests(unittest.TestCase):
    def probe(self, statuses, expected_status, attempts):
        helper = pathlib.Path(__file__).resolve().parents[1] / "ci/acceptance/helpers/vnc-probe.sh"
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            state = root / "state.json"
            state.write_text(json.dumps({"statuses": statuses, "calls": []}))
            client = root / "client.py"
            sleeper = root / "sleep"
            sleeper.write_text("#!/bin/sh\nexit 0\n")
            sleeper.chmod(0o700)
            client.write_text("""import json, pathlib, sys
path = pathlib.Path(sys.argv[1])
state = json.loads(path.read_text())
status = state['statuses'][len(state['calls'])]
state['calls'].append(sys.argv[2:])
path.write_text(json.dumps(state))
raise SystemExit(status)
""")
            result = subprocess.run(
                ["/bin/bash", str(helper), sys.executable, str(client), str(state),
                 "192.0.2.1", "password with spaces"],
                capture_output=True, text=True, timeout=10,
                env=dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"]))
            self.assertEqual(result.returncode, expected_status, result.stderr)
            calls = json.loads(state.read_text())["calls"]
            self.assertEqual(calls, [["192.0.2.1", "password with spaces"]] * attempts)

    def test_success_is_not_retried(self):
        self.probe([0, 3], 0, 1)

    def test_explicit_rejection_is_not_retried(self):
        self.probe([2, 0], 2, 1)

    def test_protocol_failure_is_not_retried(self):
        self.probe([1, 0], 1, 1)

    def test_transport_retry_preserves_success(self):
        self.probe([3, 0], 0, 2)

    def test_transport_retry_requires_explicit_rejection(self):
        self.probe([3, 2], 2, 2)

    def test_transport_failures_remain_failures_after_six_attempts(self):
        self.probe([3, 3, 3, 3, 3, 3, 0], 3, 6)


if __name__ == "__main__":
    unittest.main()
