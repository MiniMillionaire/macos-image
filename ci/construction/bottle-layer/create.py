#!/usr/bin/env python3
"""Create a pinned MISO Base bottle layer from a stopped and verified software factory."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

from approve_source import Rejected, qualify
from package_layer import package
from software_common import require


def publish_directory(staging, output):
    rename = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True).renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename_excl = 0x04
    if rename(os.fsencode(staging), os.fsencode(output), rename_excl) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def create(args):
    require(args.output.parent.is_dir() and not os.path.lexists(args.output), "Output must be a new path")
    with tempfile.TemporaryDirectory(prefix=".bottle-layer-", dir=args.output.parent) as temporary:
        staging = Path(temporary)
        evidence = staging / "qualification"
        evidence.mkdir()
        decision = qualify(args.policy, args.policy_sha256, args.receipt, args.receipt_sha256, args.source_data, evidence)
        (evidence / "approval.json").write_text(json.dumps(decision, indent=2, sort_keys=True) + "\n")
        bundle = staging / "layer"
        bundle.mkdir()
        sha = package(args.source_data, args.receipt, args.receipt_sha256, evidence, bundle)
        publish_directory(bundle, args.output)
        return sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--policy-sha256", required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--source-data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        sha = create(args)
    except (KeyError, OSError, ValueError, TypeError, tarfile.TarError, subprocess.CalledProcessError) as error:
        detail = str(error) if isinstance(error, ValueError) else type(error).__name__
        print("Bottle layer rejected: " + detail, file=sys.stderr)
        if isinstance(error, Rejected):
            print(json.dumps(error.items), file=sys.stderr)
        return 1
    print(sha)
    return 0


if __name__ == "__main__":
    sys.exit(main())
