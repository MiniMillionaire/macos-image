#!/usr/bin/env python3
"""Read the public SSH identity from an independent read-only Tart disk clone."""
import os
from pathlib import Path
import re
import sys

from factory_vm import readonly_data
from software_common import require
from software_volume import Volume


def public_key(scope):
    try:
        with scope.regular("private/etc/ssh/ssh_host_ed25519_key.pub") as stream:
            raw = stream.read(4097)
    except FileNotFoundError:
        return None
    fields = raw.split()
    require(0 < len(raw) <= 4096 and len(fields) >= 2 and fields[0] == b"ssh-ed25519" and
            re.fullmatch(rb"[A-Za-z0-9+/=]+", fields[1]), "Invalid public SSH host key")
    return b"miso-bootstrap-fixture " + b" ".join(fields[:2]) + b"\n"


def main(disk):
    require(disk.resolve(strict=True) == disk and disk.is_file(), "Expected an independent regular disk")
    with readonly_data(disk) as (mount, _):
        scope = Volume(mount)
        try:
            key = public_key(scope)
        finally:
            os.close(scope.fd)
    if key is None:
        return 75
    sys.stdout.buffer.write(key)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Expected a single disk path")
    raise SystemExit(main(Path(sys.argv[1])))
