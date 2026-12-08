import io
import json
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


checker = Path(__file__).resolve().parents[1] / "ci/acceptance/check-control-crashes.py"
name = "ScreenshotControls"
host = {"procName": name, "procPath": f"/System/Applications/{name}",
        "osVersion": {"train": "macOS 27.3"}, "exception": {"signal": "SIGTRAP"}}


def run(header, body, *, single=False, filename=None):
    data = json.dumps(body).encode() if single else (json.dumps(header) + "\n" + json.dumps(body)).encode()
    item = tarfile.TarInfo(filename or f"DiagnosticReports/{name}-fixture.ips")
    item.size = len(data)
    with tempfile.TemporaryDirectory() as temp:
        archive = Path(temp) / "diagnostics.tar"
        with tarfile.open(archive, "w") as output:
            output.addfile(item, io.BytesIO(data))
        return subprocess.run([sys.executable, checker, archive], capture_output=True)


assert b"Stock macOS control trapped" in run({}, host).stderr
assert run({}, host, single=True).returncode == 1
assert run({"is_simulated": 1}, host).returncode == 0
assert run({}, dict(host, isSimulated=1)).returncode == 0
assert run({}, dict(host, osVersion={"train": "watchOS 27.3"})).returncode == 0
assert run({}, dict(host, procPath="/Library/Developer/CoreSimulator/Device")).returncode == 0
assert run({}, dict(host, exception={"signal": "SIGKILL"})).returncode == 0
assert run({}, host, filename="DiagnosticReports/._ScreenshotControls-fixture.ips").returncode == 0
assert run({}, {"bug_type": "resource"}).returncode == 0
assert run({}, {"exception": {"signal": "SIGTRAP"}}).returncode != 0
