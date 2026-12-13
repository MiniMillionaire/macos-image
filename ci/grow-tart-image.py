#!/usr/bin/env python3
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import struct
import subprocess
import sys
from uuid import UUID
from zlib import crc32

PARTITIONS = tuple(UUID(guid) for guid in (
    "69646961-6700-11aa-aa11-00306543ecac",
    "7c3457ef-0000-11aa-aa11-00306543ecac",
    "52637672-7900-11aa-aa11-00306543ecac",
))
MAX_SLACK = 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def partition_table(stream, sector, offset, capacity):
    stream.seek(offset)
    header = stream.read(92)
    require(len(header) == 92 and header[:8] == b"EFI PART", "Missing GPT header")
    length, checksum = struct.unpack_from("<II", header, 12)
    require(length == 92 and crc32(header[:16] + bytes(4) + header[20:]) == checksum, "Invalid GPT checksum")
    current, alternate = struct.unpack_from("<QQ", header, 24)
    last = capacity // sector - 1
    require(current == offset // sector and {current, alternate} == {1, last}, "Unexpected GPT location")
    table, count, width, checksum = struct.unpack_from("<QIII", header, 72)
    require(3 <= count <= 4096 and width == 128 and (table * sector + count * width) <= capacity,
            "Unexpected GPT table size")
    stream.seek(table * sector)
    data = stream.read(count * width)
    require(len(data) == count * width and crc32(data) == checksum, "Invalid partition table")
    rows = []
    for i in range(0, len(data), width):
        if data[i:i+16] != bytes(16):
            rows.append((UUID(bytes_le=data[i:i+16]), *struct.unpack_from("<QQ", data, i + 32)))
    return rows


def layout(disk, capacity):
    require(disk.is_file() and disk.resolve() == disk and disk.stat().st_size == capacity,
            "Expected an existing raw image with the requested capacity")
    with disk.open("rb") as stream:
        for sector in (512, 4096):
            stream.seek(sector)
            if stream.read(8) == b"EFI PART":
                break
        else:
            raise ValueError("No supported GPT sector size")
        rows = partition_table(stream, sector, sector, capacity)
        require(rows == partition_table(stream, sector, capacity - sector, capacity), "GPT copies disagree")
        require(tuple(row[0] for row in rows) == PARTITIONS, "Expected ISC, system APFS and Recovery")
        (_, isc_start, isc_end), (_, start, end), (_, recovery, recovery_end) = rows
        require(0 < isc_start <= isc_end < start <= end < recovery <= recovery_end < capacity // sector,
                "Invalid partition boundaries")
        require(capacity - (recovery_end + 1) * sector <= MAX_SLACK, "Recovery has not been relocated")
        stream.seek(start * sector)
        superblock = stream.read(48)
        require(superblock[32:36] == b"NXSB", "Missing system APFS container superblock")
        block_size, blocks = struct.unpack_from("<IQ", superblock, 36)
        partition = (end - start + 1) * sector
        require(block_size >= 4096 and block_size & (block_size - 1) == 0 and blocks * block_size == partition,
                "APFS capacity differs from its GPT partition")
        return {"diskBytes": capacity, "systemBytes": partition, "gapBeforeRecoveryBytes": (recovery-end-1)*sector}


def grow(disk, capacity):
    before = layout(disk, capacity)
    if before["gapBeforeRecoveryBytes"] <= MAX_SLACK:
        return before
    opened = subprocess.run(["/usr/sbin/lsof", "-t", str(disk)], capture_output=True)
    require(opened.returncode == 1 and not opened.stdout and not opened.stderr, "Disk is open or could not be inspected")
    identity = disk.stat()
    attach = subprocess.check_output(["/usr/bin/hdiutil", "attach", "-nomount", "-readwrite", "-plist", str(disk)])
    entities = plistlib.loads(attach)["system-entities"]
    whole, = [e["dev-entry"] for e in entities if e.get("content-hint") == "GUID_partition_scheme"]
    require(re.fullmatch(r"/dev/disk[0-9]+", whole), "Unexpected attached disk identifier")
    try:
        current = disk.stat()
        require((current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino), "Image path changed")
        inventory = plistlib.loads(subprocess.check_output(["/usr/bin/hdiutil", "info", "-plist"]))["images"]
        require(any(Path(i["image-path"]).resolve() == disk and
                    any(e.get("dev-entry") == whole for e in i["system-entities"]) for i in inventory),
                "Attached device does not belong to the candidate image")
        record, = plistlib.loads(subprocess.check_output(["/usr/sbin/diskutil", "list", "-plist", whole]))["AllDisksAndPartitions"]
        parts = record["Partitions"]
        require(record["DeviceIdentifier"] == whole[5:] and record["Size"] == capacity and
                [part["Content"] for part in parts] == ["Apple_APFS_ISC", "Apple_APFS", "Apple_APFS_Recovery"] and
                parts[1]["DeviceIdentifier"] == whole[5:]+"s2" and parts[1]["Size"] == before["systemBytes"],
                "Attached partition layout differs from the candidate")
        subprocess.run(["/usr/sbin/diskutil", "apfs", "resizeContainer", whole+"s2", "0"], check=True,
                       stdout=sys.stderr)
    finally:
        subprocess.run(["/usr/bin/hdiutil", "detach", whole], check=True, stdout=sys.stderr)
    result = layout(disk, capacity)
    require(result["gapBeforeRecoveryBytes"] <= MAX_SLACK and result["systemBytes"] > before["systemBytes"],
            f"Growth did not persist on the detached image: {result}")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("disk", type=Path)
    parser.add_argument("bytes", type=int)
    parser.add_argument("--check", action="store_true", help="Verify an already expanded disk without attaching it")
    args = parser.parse_args()
    try:
        result = layout(args.disk, args.bytes) if args.check else grow(args.disk, args.bytes)
        print(json.dumps(result), flush=True)
        require(result["gapBeforeRecoveryBytes"] <= MAX_SLACK, "System APFS has not filled the available space")
    except (OSError, ValueError, KeyError, struct.error, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
