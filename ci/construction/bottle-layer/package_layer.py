import base64
import decimal
import gzip
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
from urllib.parse import unquote

from software_common import digest, json_bytes, regular_input, require, restricted, safe_rel
from software_volume import Volume, ownership_enabled
from source_inventory import CONFIGS, PREFIX, in_domain


def file_hash(path):
    with regular_input(path) as stream:
        return digest(stream)


def approved_upserts(qualified, expected):
    plan = qualified / "approved-paths.jsonl.gz"
    require(file_hash(plan) == expected, "Approval plan digest mismatch")
    upserts = {}
    with gzip.open(plan, "rb") as stream:
        for line in stream:
            row = json_bytes(line)
            path = row["path"]
            require(safe_rel(path) and in_domain(path), "Unexpected approved path")
            if row["op"] != "upsert":
                continue
            require(path not in CONFIGS and path not in upserts and row["nativeMetadata"]["path"] == path, "Invalid approved upsert")
            if row.get("source") == "verifiedBottle":
                require(restricted(path.split("/")), "Invalid upstream exception")
            else:
                require(not restricted(path.split("/")), "Sensitive path cannot be copied from the source")
            upserts[path] = row
    require(upserts, "No approved software to package")
    return upserts


def write_archive(source, qualified, upserts, archive):
    volume = Volume(source)
    try:
        require(ownership_enabled(volume.path), "Source ownership must be enabled")
        approved_parents = set()
        paths = []
        for path, entry in upserts.items():
            if entry.get("source") == "verifiedBottle":
                continue
            parent = path.rsplit("/", 1)[0]
            if parent not in approved_parents:
                with volume.directory(parent):
                    pass
                approved_parents.add(parent)
            node = (volume.path / path).lstat()
            kind = entry["nativeMetadata"]["kind"]
            require(node.st_dev == volume.dev and
                    {"file": stat.S_ISREG, "directory": stat.S_ISDIR, "symlink": stat.S_ISLNK}[kind](node.st_mode),
                    "The stopped source has an unexpected type or volume")
            paths.append(path)
        require(paths, "Missing ordinary bottle software")
        with tempfile.TemporaryFile() as listing:
            for path in paths:
                listing.write(os.fsencode(path) + b"\0")
            listing.seek(0)
            subprocess.run(["/usr/bin/tar", "-cf", str(archive), "--format", "pax", "--no-mac-metadata",
                            "--acls", "--xattrs", "--fflags", "--no-recursion", "--null", "-C", str(volume.path),
                            "-T", "-"], stdin=listing, check=True)
    finally:
        os.close(volume.fd)
    with tarfile.open(archive, "a", format=tarfile.PAX_FORMAT) as tar:
        for path, entry in upserts.items():
            if entry.get("source") != "verifiedBottle":
                continue
            metadata = entry["nativeMetadata"]
            require(not metadata["flags"] and not metadata["xattrs"] and metadata["aclSHA256"] is None,
                    "Upstream replacement includes unbound native metadata")
            info = tarfile.TarInfo(path)
            info.uid, info.gid, info.mode = metadata["uid"], metadata["gid"], metadata["mode"]
            seconds, ns = divmod(metadata["mtime_ns"], 10**9)
            info.mtime = seconds
            info.pax_headers = {"mtime": f"{seconds}.{ns:09d}"}
            if entry["sourceProofType"] == "homebrewPrefixLink":
                require(metadata["kind"] == "symlink" and metadata["link"] == os.path.relpath(entry["derivedLinkTo"], os.path.dirname(path)),
                        "Invalid derived prefix link")
                info.type, info.linkname = tarfile.SYMTYPE, metadata["link"]
                tar.addfile(info)
            else:
                proof = entry["verifiedBottle"]
                require(entry["sourceProofType"] == "bottleMember" and metadata["kind"] == "file" and
                        path == PREFIX + "/Cellar/" + proof["member"] and metadata["sha256"] == proof["sha256"],
                        "Invalid original bottle member")
                with (qualified / "verified-bottle-files" / path).open("rb") as stream:
                    require(digest(stream) == proof["sha256"], "Rebuilt member differs from approved archive")
                    stream.seek(0)
                    info.size = metadata["bytes"]
                    tar.addfile(info, stream)


def archive_xattrs(headers):
    attrs = {}
    for key, text in headers.items():
        if key.startswith("LIBARCHIVE.xattr."):
            name = unquote(key[len("LIBARCHIVE.xattr."):])
            value = base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
        elif key.startswith("SCHILY.xattr."):
            name = key[len("SCHILY.xattr."):]
            value = text.encode("utf-8", "surrogateescape")
        else:
            continue
        item = {"bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()}
        require(name not in attrs or attrs[name] == item, "Inconsistent archive extended attribute")
        attrs[name] = item
    return attrs


def verify_archive(archive, upserts):
    seen = set()
    carriers = set()
    groups = {}
    with tarfile.open(archive, "r|") as tar:
        for entry in tar:
            path = entry.name.rstrip("/")
            require(path in upserts and path not in seen, "Archive contains an unapproved or repeated member")
            native = upserts[path]["nativeMetadata"]
            mtime = decimal.Decimal(str(entry.pax_headers.get("mtime", entry.mtime))) * 10**9
            require((entry.uid, entry.gid, entry.mode, mtime) == (native["uid"], native["gid"], native["mode"], native["mtime_ns"]),
                    "Archive changed ownership, mode or modification time")
            require(archive_xattrs(entry.pax_headers) == native["xattrs"], "Archive extended attributes differ")
            group = native.get("hardlinkGroup")
            if group is not None:
                groups[group] = groups.get(group, 0) + 1
                if entry.isreg():
                    require(group not in carriers, "Hardlink set was materialized as separate files")
                    carriers.add(group)
            if entry.islnk():
                target = entry.linkname
                require(target in seen and native["kind"] == "file" and "hardlinkGroup" in native and
                        native["hardlinkGroup"] == upserts[target]["nativeMetadata"].get("hardlinkGroup"), "Invalid archive hardlink")
            elif native["kind"] == "file":
                require(entry.isreg() and entry.size == native["bytes"], "Invalid archive file")
                with tar.extractfile(entry) as stream:
                    require(digest(stream) == native["sha256"], "Archived file digest differs from the native inventory")
            elif native["kind"] == "symlink":
                require(entry.issym() and entry.linkname == native["link"], "Invalid archived symlink")
            else:
                require(entry.isdir() and native["kind"] == "directory", "Invalid archived directory")
            seen.add(path)
    require(seen == upserts.keys(), "Archive omits approved software paths")
    for group, count in groups.items():
        require(group in carriers and group in upserts and count == upserts[group]["nativeMetadata"]["linkCount"],
                "Archived hardlink set is incomplete")


def package(source_data, receipt_path, receipt_sha, qualified, output):
    receipt = json_bytes(receipt_path.read_bytes())
    approval = json_bytes((qualified / "approval.json").read_bytes())
    require(approval["qualification"] == "approved-source" and approval["sourceReceiptSHA256"] == receipt_sha and
            file_hash(receipt_path) == receipt_sha, "Qualification does not match the source receipt")
    upserts = approved_upserts(qualified, approval["approvedPathsSHA256"])
    archive = output / "software.pax"
    write_archive(source_data, qualified, upserts, archive)
    verify_archive(archive, upserts)
    names = ((receipt_path, "source-receipt.json", receipt_sha),
             (qualified/"approval.json", "approval.json", file_hash(qualified/"approval.json")),
             (qualified/"approved-paths.jsonl.gz", "approved-paths.jsonl.gz", approval["approvedPathsSHA256"]))
    control = receipt_path.parent / "control"
    for source, name, expected in (*names, *((control/n, n, receipt["artifacts"][n]) for n in ("before.jsonl.gz", "after.jsonl.gz"))):
        target = output / name
        shutil.copyfile(source, target)
        require(file_hash(target) == expected, "Layer attachment changed before packaging")
    files = [{"path": p.name, "bytes": p.stat().st_size, "sha256": file_hash(p)} for p in sorted(output.iterdir())]
    manifest = {"schemaVersion": 1, "stage": "base-bottles", "target": receipt["target"], "sourceReceiptSHA256": receipt_sha,
                "source02DiskSHA256": receipt["bootstrapDiskSHA256"], "files": files}
    for field in ("recipeSHA256", "resolutionSHA256", "selectionSHA256", "source02ManifestSHA256"):
        manifest[field] = receipt[field]
    dest = output / "layer-manifest.json"
    dest.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return file_hash(dest)
