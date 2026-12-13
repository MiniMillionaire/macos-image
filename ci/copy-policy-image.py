#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import stat
import sys


def copy_changes(source, clone):
    if source.resolve() != source or clone.resolve() != clone:
        raise ValueError("Expected canonical image paths")
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src, \
         os.fdopen(os.open(clone, os.O_RDWR | os.O_NOFOLLOW), "r+b") as dst:
        initial, current = os.fstat(src.fileno()), os.fstat(dst.fileno())
        if (not stat.S_ISREG(initial.st_mode) or not stat.S_ISREG(current.st_mode)
                or os.path.samestat(initial, current) or initial.st_size != current.st_size
                or current.st_nlink != 1):
            raise ValueError("Expected distinct equal-sized regular image files and an exclusive destination")

        source_hash = hashlib.sha256()
        changed = 0
        while True:
            expected = src.read(1024 * 1024)
            if not expected:
                break
            source_hash.update(expected)
            observed = dst.read(len(expected))
            if len(observed) != len(expected):
                raise ValueError("Destination size changed during copy")
            if observed != expected:
                dst.seek(-len(expected), os.SEEK_CUR)
                dst.write(expected)
                changed += len(expected)
        dst.flush()
        os.fsync(dst.fileno())
        dst.seek(0)
        copied_hash = hashlib.sha256()
        for block in iter(lambda: dst.read(4 * 1024 * 1024), b""):
            copied_hash.update(block)
        if copied_hash.digest() != source_hash.digest():
            raise ValueError("Copied image differs from the stopped policy result")
        return {"bytes": initial.st_size, "writtenBytes": changed, "sha256": copied_hash.hexdigest()}


if __name__ == "__main__":
    print(json.dumps(copy_changes(Path(sys.argv[1]), Path(sys.argv[2]))))
