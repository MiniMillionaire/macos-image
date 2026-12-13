#!/usr/bin/env python3
import argparse
import fcntl
import os
from pathlib import Path
import re
import sys

from source import apps, source
from prepare import prepare
from factory_inputs import rooted
from software_common import require


def main():
    parser = argparse.ArgumentParser(description="Complete the stock-protection Base application checkpoint.")
    parser.add_argument("--run", required=True, type=int)
    parser.add_argument("--attempt", required=True, type=int)
    parser.add_argument("--request", required=True)
    parser.add_argument("--runs-directory", required=True, type=Path)
    parser.add_argument("--reuse-stopped", help="Prior incomplete request under this same registered 07")
    phase = parser.add_mutually_exclusive_group()
    phase.add_argument("--prepare-only", action="store_true")
    phase.add_argument("--through-policy", action="store_true")
    phase.add_argument("--through-guest", action="store_true")
    parser.add_argument("--miso", type=Path)
    parser.add_argument("--miso-sha256")
    parser.add_argument("--receipt-path", type=Path)
    args = parser.parse_args()
    require(os.geteuid() != 0 and args.run > 0 and args.attempt > 0 and
            re.fullmatch(r"(?:local-)?[1-9][0-9]*-[1-9][0-9]*", args.request), "Invalid finalizer request")
    producer, bottle, app, identity, data = source(args.runs_directory.resolve(strict=True), args.run, args.attempt,
                                                    os.environ.get("TRUSTED_ACTOR") or "cocoa-xu")
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK", "MISO_ROOT_COMMAND"):
        os.environ.pop(key, None)
    slot = rooted(producer, "final-base")
    slot.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(slot / ".lock", os.O_NOFOLLOW | os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        marker = rooted(slot, "final-base.json")
        if marker.exists() and not args.prepare_only:
            from finish import checked_final
            checked_final(slot, marker, identity, args.miso, args.miso_sha256)
            require(args.receipt_path is not None, "Missing receipt destination")
            args.receipt_path.write_text(str(marker) + "\n")
            return
        job = rooted(slot, args.request)
        record = job / "prepared.json"
        if record.is_file():
            prepared = apps.upstream.read_json(record)
            require(prepared["source"] == identity, "Prepared image belongs to another source")
        else:
            job.mkdir(mode=0o700)
            reuse = None
            if args.reuse_stopped:
                require(re.fullmatch(r"(?:local-)?[1-9][0-9]*-[1-9][0-9]*", args.reuse_stopped) and
                        args.reuse_stopped != args.request, "Invalid stopped recovery source")
                reuse = rooted(slot, args.reuse_stopped)
            prepared = prepare(job, producer, bottle, app, identity, data, reuse)
        if args.prepare_only:
            print(record)
            return
        if args.through_policy:
            from finish import migrate_policy
            print(migrate_policy(job, prepared))
            return
        require(args.miso and args.receipt_path and re.fullmatch(r"[a-f0-9]{64}", args.miso_sha256 or ""), "Finalization requires the release CLI and a receipt destination")
        from finish import complete
        final = complete(job, slot, prepared, app, args.miso, args.miso_sha256, args.through_guest)
        args.receipt_path.write_text(str(final) + "\n")


if __name__ == "__main__":
    main()
