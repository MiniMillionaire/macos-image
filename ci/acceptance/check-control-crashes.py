import json
import sys
import tarfile
from pathlib import PurePosixPath


CONTROLS = {"ScreenshotControls", "DisplayControls", "WindowManagerControlsExtension"}


def control_traps(archive):
    for member in archive:
        name = PurePosixPath(member.name).name
        process = name.partition("-")[0]
        if not member.isfile() or process not in CONTROLS or not name.endswith(".ips"):
            continue
        if member.size > 4 * 1024 * 1024:
            raise ValueError(f"Oversized control report: {name}")
        raw = archive.extractfile(member).read().decode("utf-8").lstrip()
        header, end = json.JSONDecoder().raw_decode(raw)
        report = json.loads(raw[end:]) if raw[end:].strip() else header
        if header.get("is_simulated") or report.get("isSimulated"):
            continue
        if (report.get("exception") or {}).get("signal") != "SIGTRAP":
            continue
        if (report["procName"] == process and report["procPath"].startswith("/System/")
                and report["osVersion"]["train"].startswith("macOS ")):
            yield name


if __name__ == "__main__":
    with tarfile.open(sys.argv[1]) as archive:
        failures = list(control_traps(archive))
    for name in failures:
        print(f"Stock macOS control trapped: {name}", file=sys.stderr)
    sys.exit(bool(failures))
