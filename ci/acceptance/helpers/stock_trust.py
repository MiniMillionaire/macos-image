#!/usr/bin/env python3
import base64
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT_SET_SHA256 = "bb067a0a5740a432838f16c7727ba418f9d644ce6a4507621a362d9504d4b27d"
MOZILLA_PEM_SHA256 = "6a0af4e5c9aeccc396500856e5cd1dcfa23f098c6cf8c76985b9d61ece61c337"


def expected_root_set(target):
    if target in ({"product_version": "27.3", "product_build": "26C62"},
                  {"product_version": "27.3.1", "product_build": "26C91"},
                  {"product_version": "27.4", "product_build": "26D5036g"}):
        return "b957f2327239b379b3c3098d2c9c2d9b5df4f284e0305fe9bb6b95fd97072469"
    return ROOT_SET_SHA256


def digest(data):
    return hashlib.sha256(data).hexdigest()


def roots(pem):
    ders = re.findall(rb"-----BEGIN CERTIFICATE-----\s*(.*?)\s*-----END CERTIFICATE-----", pem, re.DOTALL)
    return {digest(base64.b64decode(b"".join(cert.split()), validate=True)) for cert in ders}


def set_digest(values):
    return digest(("\n".join(sorted(values)) + "\n").encode("ascii"))


def inspect():
    raw = Path("/private/tmp/stock-trust-classification.json").read_bytes()
    profile = json.loads(raw)
    apple = {entry["sha256"].lower() for entry in profile["entries"] if entry.get("included") is True}
    mozilla = Path("/opt/homebrew/Cellar/ca-certificates/2026-12-03/share/ca-certificates/cacert.pem").read_bytes()
    if digest(mozilla) != MOZILLA_PEM_SHA256 or len(apple) != profile["selected_count"]:
        raise ValueError("Wrong Mozilla package or Apple root classification")
    expected = apple | roots(mozilla)
    pem = Path("/opt/homebrew/etc/ca-certificates/cert.pem").read_bytes()
    if set_digest(expected) != expected_root_set(profile["target"]) or roots(pem) != expected:
        raise ValueError("Installed CA bundle differs from the approved Apple and Mozilla roots")
    program = ("import hashlib,json,ssl; print(json.dumps(sorted(hashlib.sha256(c).hexdigest() "
               "for c in ssl.create_default_context().get_ca_certs(binary_form=True))))")
    binary = "/opt/homebrew/opt/python@3.15/bin/python3.15"
    actual = json.loads(subprocess.check_output([binary, "-I", "-c", program], timeout=60))
    if actual != sorted(expected):
        raise ValueError("Default Homebrew Python trust differs from the accepted DER set")
    session = subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True).strip()
    return {"bootSession": session, "classificationSHA256": digest(raw),
            "fingerprintsSHA256": set_digest(expected), "bundleSHA256": digest(pem),
            "appleRoots": len(apple), "rootCount": len(expected), "pythonDefaultMatches": True}


if __name__ == "__main__":
    print(json.dumps(inspect()))
