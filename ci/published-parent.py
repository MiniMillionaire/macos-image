import argparse
import hashlib
import json
import re
import sys
from pathlib import Path


TART = "application/vnd.cirruslabs.tart."
RAW_SIZE = "org.cirruslabs.tart.uncompressed-size"
RAW_DIGEST = "org.cirruslabs.tart.uncompressed-content-digest"
DISK_SIZE = "org.cirruslabs.tart.uncompressed-disk-size"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def record(name, size, sha256):
    return {"path": name, "bytes": size, "sha256": sha256}


def verified_disk(path, layers, expected_size):
    whole = hashlib.sha256()
    total = 0
    with path.open("rb") as disk:
        for index, layer in enumerate(layers):
            require(layer["mediaType"] in {TART + "disk.v2", TART + "disk.v2+zstd"},
                    f"Unsupported disk layer {index}")
            annotations = layer["annotations"]
            count = int(annotations[RAW_SIZE])
            require(0 < count <= 512 << 20 and total + count <= expected_size,
                    f"Invalid disk layer size at {index}")
            part = hashlib.sha256()
            remaining = count
            while remaining:
                block = disk.read(min(4 << 20, remaining))
                require(block, f"Short read at disk layer {index}")
                part.update(block)
                whole.update(block)
                remaining -= len(block)
            require("sha256:" + part.hexdigest() == annotations[RAW_DIGEST],
                    f"Published disk content differs at layer {index}")
            total += count
        require(total == expected_size and not disk.read(1), "Wrong published disk length")
    return record("disk.img", total, whole.hexdigest())


def derive(receipts, construction, vm, raw_manifest, reference):
    publication = json.loads((receipts / "publication.json").read_bytes())
    shrink = json.loads((receipts / "disk-shrink.json").read_bytes())
    export = json.loads((receipts / "export.json").read_bytes())
    original_bytes = construction.read_bytes()
    original = json.loads(original_bytes)
    original_hash = hashlib.sha256(original_bytes).hexdigest()
    require(export["sourceManifest"] == record("manifest.json", len(original_bytes), original_hash),
            "Wrong construction manifest")
    require(re.fullmatch(r"[^@]+@sha256:[0-9a-f]{64}", reference) and
            publication["reference"] == reference and publication["target"] == export["target"] ==
            original["target"], "Wrong published parent")
    require(publication["uploaded"] is True and publication["vmStarted"] is False and
            publication["runtimeVerified"] is False and export["vmStarted"] is False and
            original["construction_vm_started"] is False and original["runtime_verified"] is False,
            "Expected a published offline image")
    require(publication["diskShrink"] == shrink and shrink["version"] == 1 and
            0 < shrink["afterBytes"] < shrink["beforeBytes"], "Missing disk shrink provenance")
    published_bytes = raw_manifest.read_bytes()
    require(reference.endswith("@sha256:" + hashlib.sha256(published_bytes).hexdigest()),
            "Wrong OCI manifest digest")
    manifest = json.loads(published_bytes)
    layers = manifest["layers"]
    after = shrink["afterBytes"]
    require(manifest["schemaVersion"] == 2 and
            manifest["mediaType"] == "application/vnd.oci.image.manifest.v1+json" and
            3 <= len(layers) <= 4098 and manifest["annotations"][DISK_SIZE] == str(after),
            "Wrong OCI disk geometry")
    exported = {item["path"]: item for item in export["files"]}
    files = {item["path"]: item for item in original["files"]}
    require(files["disk.img"] == exported["disk.img"] and
            files["disk.img"]["bytes"] == shrink["beforeBytes"], "Wrong pre-shrink disk")
    for name, layer, kind in (("config.json", layers[0], "config"), ("nvram.bin", layers[-1], "nvram")):
        require(layer["mediaType"] == TART + kind + ".v1" and
                0 < layer["size"] <= (1 << 20 if kind == "config" else 64 << 20),
                f"Invalid published {name} descriptor")
        path = vm / name
        require(path.stat().st_size == layer["size"], f"Wrong published {name} size")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        require(layer["digest"] == "sha256:" + digest and
                exported[name] == record(name, layer["size"], digest), f"Wrong published {name}")
    require(files["aux.bin"] == record("aux.bin", exported["nvram.bin"]["bytes"],
                                       exported["nvram.bin"]["sha256"]), "Wrong original auxiliary storage")
    disk = verified_disk(vm / "disk.img", layers[1:-1], after)
    original["files"] = [disk if item["path"] == "disk.img" else item for item in original["files"]]
    original["published_disk"] = {"reference": reference, "source_manifest_sha256": original_hash}
    return original


def main():
    parser = argparse.ArgumentParser(description="Bind an offline import to the published shrunken disk")
    for name in ("receipts", "construction", "vm", "oci_manifest"):
        parser.add_argument(name, type=Path)
    parser.add_argument("reference")
    args = parser.parse_args()
    try:
        result = derive(args.receipts, args.construction, args.vm, args.oci_manifest, args.reference)
    except (KeyError, OSError, TypeError, ValueError) as error:
        sys.exit(f"Cannot verify published parent: {error}")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
