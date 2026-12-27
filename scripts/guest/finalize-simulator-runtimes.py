#!/usr/bin/env python3
import json
from pathlib import Path
import subprocess
import sys
import time


def simctl(*args):
    return subprocess.check_output(["/usr/bin/xcrun", "simctl", "runtime", *args], text=True, timeout=90)


def registrations(images, expected):
    ready, superseded = [], []
    if {image["build"] for image in images} != set(expected):
        return [], []
    for build, requirement in expected.items():
        group = [image for image in images if image["build"] == build]
        matches = [image for image in group if image["state"] == "Ready"]
        if len(matches) != 1:
            return [], []
        current, = matches
        platform = "xrOS" if requirement["platform"] == "visionOS" else requirement["platform"]
        runtime = "com.apple.CoreSimulator.SimRuntime." + platform + "-" + requirement["version"].replace(".", "-")
        if (current["kind"] == "Legacy Download" or current["version"] != requirement["version"] or
                not (current["runtimeIdentifier"] == runtime or current["runtimeIdentifier"].startswith(runtime + "-"))):
            return [], []
        for other in group:
            if other == current:
                continue
            same_asset = current.get("path", "").startswith("/System/Library/AssetsV2/") and all(
                current.get(key) and current[key] == other.get(key)
                for key in ("path", "kind", "runtimeIdentifier", "platformIdentifier"))
            if not (same_asset and other["state"] == "Unusable" and other["deletable"] is True):
                return [], []
            superseded.append(other["identifier"])
        ready.append(current)
    return ready, superseded


def main():
    requirements = json.loads(Path(sys.argv[1]).read_bytes())["runtimes"]
    expected = {item["build"]: item for item in requirements}
    if not expected or len(expected) != len(requirements):
        raise ValueError("Expected distinct simulator builds")
    started = stable_since = time.monotonic()
    previous = None
    retired = []
    while time.monotonic() - started < 300:
        subprocess.run(["/usr/bin/xcrun", "simctl", "list", "runtimes", "-j"], stdout=subprocess.DEVNULL, check=True, timeout=90)
        images = list(json.loads(simctl("list", "-j")).values())
        ready, stale = registrations(images, expected)
        identities = sorted(image["identifier"] for image in ready)
        now = time.monotonic()
        if identities != previous or stale:
            previous, stable_since = identities, now
        if stale:
            for identifier in identities:
                simctl("verify", "--strict", identifier)
            for identifier in stale:
                if identifier not in retired:
                    simctl("delete", identifier, "--keep-asset")
                    retired.append(identifier)
        elif identities and now - started >= 120 and now - stable_since >= 30:
            for identifier in identities:
                simctl("verify", "--strict", identifier)
            fields = ("identifier", "runtimeIdentifier", "version", "build", "kind", "state", "signatureState")
            session = subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True).strip()
            print(json.dumps({"bootSession": session, "observedSeconds": int(now - started),
                              "retiredRegistrations": retired, "runtimes": [{k: image[k] for k in fields} for image in ready]}))
            return
        time.sleep(5)
    raise RuntimeError("Simulator registrations did not stabilize")


if __name__ == "__main__":
    main()
