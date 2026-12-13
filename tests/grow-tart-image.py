#!/usr/bin/env python3
import importlib.util
import plistlib
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zlib import crc32

spec = importlib.util.spec_from_file_location("grow_image", Path(__file__).resolve().parents[1] / "ci/grow-tart-image.py")
grow_image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grow_image)


class GrowImageTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.disk = Path(self.temp.name).resolve() / "disk.img"
        self.capacity = 32 * 1024 * 1024
        self.make_image(expanded=False)

    def make_image(self, expanded):
        blocks = self.capacity // 512
        system_end = blocks - 2049 if expanded else blocks // 2 - 1
        parts = [(40, 2047), (2048, system_end), (blocks - 2048, blocks - 41)]
        table = bytearray(128 * 128)
        for i, (guid, (start, end)) in enumerate(zip(grow_image.PARTITIONS, parts)):
            table[i*128:i*128+16] = guid.bytes_le
            struct.pack_into("<QQ", table, i*128+32, start, end)
        with self.disk.open("wb") as out:
            out.truncate(self.capacity)
            for pos, alternate, lba in [(1, blocks-1, 2), (blocks-1, 1, blocks-33)]:
                header = bytearray(92)
                header[:8] = b"EFI PART"
                struct.pack_into("<II", header, 8, 0x10000, len(header))
                struct.pack_into("<QQ", header, 24, pos, alternate)
                struct.pack_into("<QIII", header, 72, lba, 128, 128, crc32(table))
                struct.pack_into("<I", header, 16, crc32(header))
                out.seek(pos*512)
                out.write(header)
                out.seek(lba*512)
                out.write(table)
            out.seek(2048*512+32)
            out.write(struct.pack("<4sIQ", b"NXSB", 4096, (system_end-2048+1)//8))

    def exercise(self, persist=True, attached_path=None):
        entities = [{"dev-entry": "/dev/disk41", "content-hint": "GUID_partition_scheme"}]
        def inspect(args):
            if args[1] == "attach":
                return plistlib.dumps({"system-entities": entities})
            if args[1] == "info":
                return plistlib.dumps({"images": [{"image-path": str(attached_path or self.disk), "system-entities": entities}]})
            self.assertEqual(args, ["/usr/sbin/diskutil", "list", "-plist", "/dev/disk41"])
            parts = [{"Content": x} for x in ("Apple_APFS_ISC", "Apple_APFS", "Apple_APFS_Recovery")]
            parts[1].update(DeviceIdentifier="disk41s2", Size=grow_image.layout(self.disk,self.capacity)["systemBytes"])
            return plistlib.dumps({"AllDisksAndPartitions": [{"DeviceIdentifier": "disk41", "Size": self.capacity, "Partitions": parts}]})
        self.actions = []
        def run(args, **kwargs):
            if args[0].endswith("lsof"):
                return subprocess.CompletedProcess(args,1,b"",b"")
            self.actions.append(args)
            if args[1] == "apfs" and persist:
                self.make_image(expanded=True)
        with patch.object(subprocess, "check_output", side_effect=inspect), patch.object(subprocess, "run", side_effect=run):
            return grow_image.grow(self.disk, self.capacity)

    def test_grow_and_recheck_detached_image(self):
        self.assertEqual(self.exercise()["gapBeforeRecoveryBytes"], 0)
        self.assertEqual(self.actions, [["/usr/sbin/diskutil","apfs","resizeContainer","/dev/disk41s2","0"],
                                       ["/usr/bin/hdiutil","detach","/dev/disk41"]])
        with patch.object(subprocess, "run", side_effect=AssertionError):
            self.assertEqual(grow_image.grow(self.disk, self.capacity)["gapBeforeRecoveryBytes"], 0)

    def test_successful_resize_that_did_not_persist(self):
        with self.assertRaisesRegex(ValueError, "did not persist"):
            self.exercise(persist=False)
        self.assertEqual(self.actions[-1][1], "detach")

    def test_wrong_attachment(self):
        with self.assertRaisesRegex(ValueError, "does not belong"):
            self.exercise(attached_path="/tmp/unrelated.img")
        self.assertEqual(len(self.actions),1)
        self.assertEqual(self.actions[0][1], "detach")

    def test_damaged_backup(self):
        with self.disk.open("r+b") as disk:
            disk.seek(-512,2)
            disk.write(bytes(8))
        with self.assertRaisesRegex(ValueError, "Missing GPT header"):
            grow_image.layout(self.disk, self.capacity)


if __name__ == "__main__":
    unittest.main()
