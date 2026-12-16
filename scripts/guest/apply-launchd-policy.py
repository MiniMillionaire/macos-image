#!/usr/bin/env python3
import json
import os
from pathlib import Path
import re
import subprocess

LAUNCHCTL = "/bin/launchctl"
RECEIPT = Path("/Library/Application Support/MISO/system-policy.json")
CONFIG = Path("/private/tmp/macos-image-components/xcode.json")


def planned_overrides(receipt, policy, target, uid):
    if receipt["target"] != target or receipt["uid"] != uid or receipt["policy"] != policy:
        raise ValueError("Service policy does not match the guest and the selected profile")
    domains = {"system": {}, f"gui/{uid}": {}}
    for service in receipt["services"]:
        if service["status"] == "not-present":
            continue
        label, state = service["label"], service["state"]
        if (service["status"] != "configured" or state not in {"enabled", "disabled"}
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", label) or not service["domains"]):
            raise ValueError("Invalid service policy entry")
        for domain in service["domains"]:
            if domain not in domains or label in domains[domain]:
                raise ValueError(f"Invalid or duplicate service target {domain}/{label}")
            domains[domain][label] = state
    return domains


def main():
    target = {k: subprocess.check_output(["/usr/bin/sw_vers", option], text=True).strip()
              for k, option in (("version", "-productVersion"), ("build", "-buildVersion"))}
    if target["build"] != os.environ["EXPECTED_BUILD"]:
        raise ValueError("Unexpected macOS build")
    policy = json.loads(CONFIG.read_bytes())["profile"]["system"]
    if policy["settings"].pop("spotlightIndexing") is not False:
        raise ValueError("Expected a boot-configured Slim profile")
    domains = planned_overrides(json.loads(RECEIPT.read_bytes()), policy, target, os.getuid())
    for domain, entries in domains.items():
        for label, state in entries.items():
            action = "disable" if state == "disabled" else "enable"
            subprocess.run(["/usr/bin/sudo", "-n", LAUNCHCTL, action, f"{domain}/{label}"], check=True)
        output = subprocess.check_output(["/usr/bin/sudo", "-n", LAUNCHCTL, "print-disabled", domain], text=True)
        actual = dict(re.findall(r'^\s*"([^"]+)"\s*=>\s*(enabled|disabled)\s*$', output, re.M))
        for label, state in entries.items():
            if actual.get(label) != state:
                raise ValueError(f"Service override did not persist in launchd: {domain}/{label}")
    print(json.dumps({"target": target, "overrides": domains}))


if __name__ == "__main__":
    main()
